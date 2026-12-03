import * as React from "react"
import { cn } from "cn"

function Textarea({ className, ...props }: React.ComponentProps<"textarea">) {
  return (
    <textarea
      data-slot="textarea"
      className={cn(
        "flex field-sizing-content min-h-20 w-full rounded-md border border-rule-strong bg-well px-3 py-2 text-base text-ink transition-colors placeholder:text-ink-soft hover:border-ink focus-visible:border-ink disabled:cursor-not-allowed disabled:border-dashed disabled:opacity-60 aria-invalid:border-rose md:text-sm",
        className
      )}
      {...props}
    />
  )
}

export { Textarea }
