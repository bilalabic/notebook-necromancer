import * as React from "react"
import { cn } from "cn"

/** A recessed field: well fill, rule-strong edge (4.6:1), rose edge when invalid. */
function Input({ className, type, ...props }: React.ComponentProps<"input">) {
  return (
    <input
      type={type}
      data-slot="input"
      className={cn(
        "h-11 w-full min-w-0 rounded-md border border-rule-strong bg-well px-3 py-1 text-base text-ink transition-colors file:inline-flex file:h-7 file:border-0 file:bg-transparent file:text-sm file:font-medium file:text-ink placeholder:text-ink-soft hover:border-ink focus-visible:border-ink disabled:pointer-events-none disabled:cursor-not-allowed disabled:border-dashed disabled:opacity-60 aria-invalid:border-rose md:h-10 md:text-sm",
        className
      )}
      {...props}
    />
  )
}

export { Input }
