"use client";

import { useActionState, useEffect, useId, useRef, useState } from "react";
import { CheckIcon, CircleAlertIcon, CircleCheckIcon, ClockIcon, InfoIcon } from "lucide-react";
import type {
  AddTargetAction,
  AddTargetState,
  ChannelType,
  Frequency,
  TargetType,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import {
  CHANNEL_FIELD,
  CHANNELS,
  FREQUENCIES,
  QUERY_HINT,
  QUERY_LABEL,
  TARGET_TYPES,
  TYPE_LABEL,
  detectFormat,
  isChannel,
  isFrequency,
  isTargetType,
  kindText,
  orcidTypo,
  tabFor,
  ACCEPTED,
} from "@/components/targets/detect-format";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { IntakeSlip } from "@/components/targets/IntakeSlip";

/**
 * The add-target form: four tabs (Paper, Person, Institution, Sub-unit), the two check
 * frequencies, a notification channel and, when there is one, where to send it.
 *
 * Format detection runs in the browser while the user types and only reads the shape of the
 * input; the panel never calls the resolver, so no title is shown. The form posts to a Server
 * Action (a stub for now) that validates again and answers with one of five states: idle,
 * invalid, already monitored, queued, daily limit reached.
 *
 * `initialState` and the `initial*` props let the design page show every state without a
 * submission.
 */

const IDLE: AddTargetState = { status: "idle" };

export interface AddTargetTabsProps {
  action: AddTargetAction;
  initialState?: AddTargetState;
  initialType?: TargetType;
  initialQuery?: string;
  initialLinkFrequency?: Frequency;
  initialCodeFrequency?: Frequency;
  initialChannel?: ChannelType;
  initialDestination?: string;
  /** Heading level of the slip's label, so a page can keep its outline in order. */
  tagHeading?: "h2" | "h3";
  className?: string;
}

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

function DetectLine({
  id,
  type,
  value,
  onSwitch,
}: {
  id: string;
  type: TargetType;
  value: string;
  onSwitch: (target: TargetType) => void;
}) {
  const trimmed = value.trim();
  let content: React.ReactNode = null;

  if (trimmed !== "") {
    const detected = detectFormat(trimmed);
    const elsewhere = tabFor(detected.kind);
    if (type === "person" && orcidTypo(trimmed)) {
      content = (
        <span>Looks like an ORCID iD, but the last character does not match. Check it for a typo.</span>
      );
    } else if (ACCEPTED[type].includes(detected.kind)) {
      content = (
        <span className="inline-flex flex-wrap items-center gap-x-2 gap-y-1">
          <CheckIcon aria-hidden="true" className="size-4 shrink-0 text-verdigris" />
          <span>
            Looks like {kindText(detected.kind)}
            {detected.kind === "name" ? "." : ":"}
          </span>
          {detected.kind === "name" ? null : (
            <code className="wrap-anywhere text-ink">{detected.normalized}</code>
          )}
        </span>
      );
    } else if (elsewhere !== null) {
      content = (
        <span className="inline-flex flex-wrap items-center gap-x-3 gap-y-1">
          <span>
            That is {kindText(detected.kind)}. It belongs on the {TYPE_LABEL[elsewhere]} tab.
          </span>
          <Button
            type="button"
            variant="link"
            className="text-sm"
            onClick={() => onSwitch(elsewhere)}
          >
            Use the {TYPE_LABEL[elsewhere]} tab
          </Button>
        </span>
      );
    } else {
      content = <span>Not recognised yet.</span>;
    }
  }

  return (
    <div id={id} role="status" className="min-h-6 text-sm text-ink-soft">
      {content}
    </div>
  );
}

function QueryField({
  uid,
  type,
  value,
  onChange,
  onSwitch,
  error,
  inputRef,
}: {
  uid: string;
  type: TargetType;
  value: string;
  onChange: (value: string) => void;
  onSwitch: (target: TargetType) => void;
  error: string | undefined;
  inputRef: React.RefObject<HTMLInputElement | null>;
}) {
  const hintId = `${uid}-hint`;
  const detectId = `${uid}-detect`;
  const errorId = `${uid}-query-error`;
  return (
    <div className="grid gap-2">
      <Label htmlFor={`${uid}-query`}>{QUERY_LABEL[type]}</Label>
      <p id={hintId} className="text-sm text-ink-soft">
        {QUERY_HINT[type]}
      </p>
      <Input
        ref={inputRef}
        id={`${uid}-query`}
        name="query"
        type="text"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        autoComplete="off"
        autoCapitalize="none"
        spellCheck={false}
        aria-required="true"
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? `${hintId} ${detectId} ${errorId}` : `${hintId} ${detectId}`}
      />
      <DetectLine id={detectId} type={type} value={value} onSwitch={onSwitch} />
      {error ? <FieldError id={errorId}>{error}</FieldError> : null}
    </div>
  );
}

function Result({ state }: { state: AddTargetState }) {
  if (state.status === "idle") return null;

  if (state.status === "invalid") {
    // A problem with the query or the destination sits beside its field and takes focus.
    if (state.field === "query" || state.field === "destination") return null;
    return (
      <Alert variant="destructive" role="status" className="page-enter">
        <CircleAlertIcon aria-hidden="true" />
        <AlertTitle>Check the form</AlertTitle>
        <AlertDescription>{state.message ?? "Something in the form needs a second look."}</AlertDescription>
      </Alert>
    );
  }

  if (state.status === "already_monitored") {
    return (
      <Alert role="status" className="page-enter">
        <InfoIcon aria-hidden="true" />
        <AlertTitle>Already monitored</AlertTitle>
        <AlertDescription>
          {state.message ?? "This target is already monitored. Nothing was added."}
        </AlertDescription>
      </Alert>
    );
  }

  if (state.status === "daily_limit") {
    return (
      <Alert role="status" className="page-enter">
        <ClockIcon aria-hidden="true" />
        <AlertTitle>Daily limit reached</AlertTitle>
        <AlertDescription>
          {state.message ??
            `The limit for new targets today is reached. This request is held and runs on ${state.runOn ?? "the next day"}.`}
        </AlertDescription>
      </Alert>
    );
  }

  return (
    <Alert role="status" className="page-enter">
      <CircleCheckIcon aria-hidden="true" />
      <AlertTitle>Queued</AlertTitle>
      <AlertDescription>
        {state.message ??
          "Queued. The engine resolves the identifier next. The title and the first check appear once it has."}
      </AlertDescription>
    </Alert>
  );
}

export function AddTargetTabs({
  action,
  initialState,
  initialType = "paper",
  initialQuery = "",
  initialLinkFrequency = "weekly",
  initialCodeFrequency = "monthly",
  initialChannel = "none",
  initialDestination = "",
  tagHeading = "h2",
  className,
}: AddTargetTabsProps) {
  const uid = useId();
  const [initial] = useState<AddTargetState>(initialState ?? IDLE);
  const [state, formAction, pending] = useActionState(action, initial);

  const [type, setType] = useState<TargetType>(initialType);
  const [queries, setQueries] = useState<Record<TargetType, string>>({
    paper: "",
    person: "",
    institution: "",
    sub_unit: "",
    [initialType]: initialQuery,
  });
  const [linkFrequency, setLinkFrequency] = useState<Frequency>(initialLinkFrequency);
  const [codeFrequency, setCodeFrequency] = useState<Frequency>(initialCodeFrequency);
  const [channel, setChannel] = useState<ChannelType>(initialChannel);
  const [destination, setDestination] = useState(initialDestination);

  const queryRef = useRef<HTMLInputElement | null>(null);
  const destinationRef = useRef<HTMLInputElement | null>(null);

  // After a submission that found a problem, move focus to the field that holds it. Nothing
  // moves on first render, so the design page can show an invalid state without stealing focus.
  useEffect(() => {
    if (state === initial || pending || state.status !== "invalid") return;
    if (state.field === "query") queryRef.current?.focus();
    if (state.field === "destination") destinationRef.current?.focus();
  }, [state, initial, pending]);

  const queryError = state.status === "invalid" && state.field === "query" ? state.message : undefined;
  const destinationError =
    state.status === "invalid" && state.field === "destination" ? state.message : undefined;

  function switchTo(target: TargetType) {
    setQueries((prev) => ({ ...prev, [target]: prev[type] }));
    setType(target);
  }

  const channelField = channel === "none" ? null : CHANNEL_FIELD[channel];

  return (
    <div
      className={cn(
        "grid gap-x-14 gap-y-10 lg:grid-cols-[minmax(0,40rem)_minmax(0,21rem)] lg:items-start",
        className,
      )}
    >
    <form action={formAction} className="grid min-w-0 gap-8">
      <input type="hidden" name="type" value={type} />

      <Tabs
        className="min-w-0"
        value={type}
        onValueChange={(next) => {
          if (isTargetType(next)) setType(next);
        }}
      >
        {/* Wraps at 320 px so all four tabs stay visible (WCAG 1.4.10); never a scrolling strip. */}
        <TabsList aria-label="What to monitor" className="h-auto flex-wrap">

          {TARGET_TYPES.map((t) => (
            <TabsTrigger key={t} value={t}>
              {TYPE_LABEL[t]}
            </TabsTrigger>
          ))}
        </TabsList>
        {TARGET_TYPES.map((t) => (
          <TabsContent key={t} value={t} className="pt-2">
            <QueryField
              uid={uid}
              type={t}
              value={queries[t]}
              onChange={(value) => setQueries((prev) => ({ ...prev, [t]: value }))}
              onSwitch={switchTo}
              error={queryError}
              inputRef={queryRef}
            />
          </TabsContent>
        ))}
      </Tabs>

      <fieldset className="m-0 grid min-w-0 gap-4 border-0 p-0">
        <legend className="mb-1 text-base font-semibold text-ink">How often to check</legend>
        <div className="grid gap-6 sm:grid-cols-2">
          <div className="grid content-start gap-2">
            <Label htmlFor={`${uid}-link`}>Link check</Label>
            <Select
              name="linkFrequency"
              value={linkFrequency}
              onValueChange={(next) => {
                if (isFrequency(next)) setLinkFrequency(next);
              }}
            >
              <SelectTrigger
                id={`${uid}-link`}
                className="w-full"
                aria-describedby={`${uid}-link-hint`}
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {FREQUENCIES.map((f) => (
                  <SelectItem key={f.value} value={f.value}>
                    {f.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <p id={`${uid}-link-hint`} className="text-sm text-ink-soft">
              How often the engine checks that data, code and supplement links still answer.
            </p>
          </div>
          <div className="grid content-start gap-2">
            <Label htmlFor={`${uid}-code`}>Code check</Label>
            <Select
              name="codeFrequency"
              value={codeFrequency}
              onValueChange={(next) => {
                if (isFrequency(next)) setCodeFrequency(next);
              }}
            >
              <SelectTrigger
                id={`${uid}-code`}
                className="w-full"
                aria-describedby={`${uid}-code-hint`}
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {FREQUENCIES.map((f) => (
                  <SelectItem key={f.value} value={f.value}>
                    {f.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <p id={`${uid}-code-hint`} className="text-sm text-ink-soft">
              How often the engine re-runs the notebook in a sandbox. This is the heavier check.
            </p>
          </div>
        </div>
      </fieldset>

      <fieldset className="m-0 grid min-w-0 gap-3 border-0 p-0">
        <legend className="mb-1 text-base font-semibold text-ink">Notifications</legend>
        <RadioGroup
          name="channel"
          value={channel}
          onValueChange={(next) => {
            if (isChannel(next)) setChannel(next);
          }}
          aria-label="Notification channel"
          className="grid-cols-2 gap-x-6 gap-y-1 sm:grid-cols-4"
        >
          {CHANNELS.map((c) => (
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
            With None, results stay on the panel. You can add a channel later.
          </p>
        ) : null}

        {channelField ? (
          <div className="grid gap-2">
            <Label htmlFor={`${uid}-destination`}>{channelField.label}</Label>
            <p id={`${uid}-destination-hint`} className="text-sm text-ink-soft">
              {channelField.hint} The engine sends the notifications, not this page.
            </p>
            <Input
              ref={destinationRef}
              id={`${uid}-destination`}
              name="destination"
              type="text"
              value={destination}
              onChange={(e) => setDestination(e.target.value)}
              placeholder={channelField.placeholder}
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              aria-required="true"
              aria-invalid={destinationError ? true : undefined}
              aria-describedby={
                destinationError
                  ? `${uid}-destination-hint ${uid}-destination-error`
                  : `${uid}-destination-hint`
              }
            />
            {destinationError ? (
              <FieldError id={`${uid}-destination-error`}>{destinationError}</FieldError>
            ) : null}
          </div>
        ) : null}
      </fieldset>

      <div className="grid gap-4">
        <div className="flex flex-wrap items-center gap-x-5 gap-y-3">
          <Button type="submit" size="lg" disabled={pending}>
            {pending ? "Adding the target" : "Add target"}
          </Button>
          <p className="max-w-[44ch] text-sm text-ink-soft">
            The format is checked here. The engine resolves the identifier after you add it.
          </p>
        </div>
        <div aria-live="polite" aria-atomic="true">
          <Result state={state} />
        </div>
      </div>
    </form>

    <aside aria-label="Intake slip" className="min-w-0 lg:sticky lg:top-6">
      <p className="text-lg font-semibold text-ink">Intake slip</p>
      <p className="mt-1 mb-4 max-w-[44ch] text-sm text-ink-soft">
        The tag this target will get. The accession number is built from the publication date and
        the DOI suffix, so it is assigned once the engine resolves the identifier. Every field stays
        empty until the engine has written it.
      </p>
      <IntakeSlip type={type} entered={queries[type]} as={tagHeading} />
    </aside>
    </div>
  );
}
