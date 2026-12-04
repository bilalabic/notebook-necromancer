"use client";

import { startTransition, useActionState, useEffect, useRef, useState } from "react";
import { CircleAlertIcon, CircleCheckIcon } from "lucide-react";

import type { SpaceChannelState } from "@/app/spaces/[spaceId]/actions";
import { ChannelFields } from "@/components/targets/TargetSettingsForm";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { isNotificationChannel, type NotificationChannel } from "@/lib/destinations";
import type { ChannelType } from "@/lib/types";
import { cn } from "@/lib/utils";

const IDLE: SpaceChannelState = { status: "idle" };

export interface SpaceChannelFormProps {
  spaceId: string;
  initialChannel: ChannelType;
  initialDestinationLast4: string | null;
  action: (previous: SpaceChannelState, formData: FormData) => Promise<SpaceChannelState>;
  className?: string;
}

/**
 * Journal space notification channel form (web-panel R16.5, R16.6, R8.6, R8.8).
 * Reuses `ChannelFields` from `TargetSettingsForm` with Slack, Telegram and Discord only.
 */
export function SpaceChannelForm({
  spaceId,
  initialChannel,
  initialDestinationLast4,
  action,
  className,
}: SpaceChannelFormProps) {
  const defaultChannel: NotificationChannel = isNotificationChannel(initialChannel)
    ? initialChannel
    : "slack";

  const [channel, setChannel] = useState<ChannelType>(defaultChannel);
  const [destination, setDestination] = useState("");
  const [editedSinceInvalid, setEditedSinceInvalid] = useState(false);
  const destinationRef = useRef<HTMLInputElement | null>(null);

  const [state, formAction, pending] = useActionState(
    async (previous: SpaceChannelState, formData: FormData) => {
      const next = await action(previous, formData);
      if (next.status === "saved") {
        // Clear any entered webhook/chat ID immediately after save (R8.6).
        setDestination("");
      }
      return next;
    },
    IDLE,
  );

  const savedChannel: ChannelType = state.status === "saved" ? state.channel : initialChannel;
  const savedLast4 = state.status === "saved" ? state.destinationLast4 : initialDestinationLast4;

  useEffect(() => {
    if (pending) return;
    if (state.status === "invalid" && state.field === "destination" && !editedSinceInvalid) {
      destinationRef.current?.focus();
    }
  }, [state, pending, editedSinceInvalid]);

  const destinationError =
    !editedSinceInvalid && state.status === "invalid" && state.field === "destination"
      ? state.message
      : undefined;
  const channelError =
    !editedSinceInvalid && state.status === "invalid" && state.field === "channel"
      ? state.message
      : undefined;

  // Dispatch via onSubmit + startTransition instead of `<form action>` so React 19 does not call
  // `form.reset()` after submission (which triggers Radix RadioGroup's reset listener and silently
  // reverts the selected channel back to `defaultChannel`).
  const handleSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (pending) return;
    setEditedSinceInvalid(false);
    const formData = new FormData(event.currentTarget);
    formData.set("spaceId", spaceId);
    formData.set("channel", channel);
    formData.set("destination", destination);
    startTransition(() => {
      formAction(formData);
    });
  };

  return (
    <form onSubmit={handleSubmit} className={cn("grid max-w-[38rem] min-w-0 gap-6", className)}>
      <input type="hidden" name="spaceId" value={spaceId} />

      <ChannelFields
        channel={channel}
        onChannelChange={(next) => {
          setChannel(next);
          setEditedSinceInvalid(true);
        }}
        destination={destination}
        onDestinationChange={(next) => {
          setDestination(next);
          setEditedSinceInvalid(true);
        }}
        savedChannel={savedChannel}
        savedLast4={savedLast4}
        allowNone={false}
        error={destinationError}
        destinationRef={destinationRef}
        legend="Space notification channel"
      />

      {channelError ? (
        <p className="flex items-start gap-2 text-sm text-rose">
          <CircleAlertIcon aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          <span>{channelError}</span>
        </p>
      ) : null}

      <div className="grid gap-4">
        <div>
          <Button type="submit" disabled={pending}>
            {pending ? "Saving channel..." : "Save notification channel"}
          </Button>
        </div>

        <div aria-live="polite" aria-atomic="true">
          {state.status === "saved" ? (
            <Alert role="status">
              <CircleCheckIcon aria-hidden="true" />
              <AlertTitle>Notification channel saved</AlertTitle>
              <AlertDescription>{state.message}</AlertDescription>
            </Alert>
          ) : null}

          {state.status === "error" ? (
            <Alert variant="destructive">
              <CircleAlertIcon aria-hidden="true" />
              <AlertTitle>Could not save channel</AlertTitle>
              <AlertDescription>{state.message}</AlertDescription>
            </Alert>
          ) : null}
        </div>
      </div>
    </form>
  );
}
