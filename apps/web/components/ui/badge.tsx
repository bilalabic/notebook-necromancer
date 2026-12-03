import * as React from "react"
import { cva, type VariantProps } from "class-variance-authority"
import { cn } from "cn"
import { Slot } from "radix-ui"

/** A small outlined tag in sentence case. Status never relies on colour: the text says it. */
const badgeVariants = cva(
  "group/badge inline-flex min-h-6 w-fit shrink-0 items-center justify-center gap-1.5 overflow-hidden rounded-sm border px-2 py-0.5 text-xs font-medium whitespace-nowrap transition-colors [&>svg]:pointer-events-none [&>svg]:size-3.5",
  {
    variants: {
      variant: {
        default: "border-rule-strong bg-transparent text-ink [a]:hover:border-ink",
        secondary: "border-rule bg-surface text-ink [a]:hover:border-rule-strong",
        destructive: "border-rose bg-transparent text-rose",
        outline: "border-rule-strong bg-transparent text-ink [a]:hover:border-ink",
        ghost: "border-transparent text-ink-soft [a]:hover:text-ink",
        link: "border-transparent text-ink underline decoration-rule-strong underline-offset-4",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  }
)

function Badge({
  className,
  variant = "default",
  asChild = false,
  ...props
}: React.ComponentProps<"span"> &
  VariantProps<typeof badgeVariants> & { asChild?: boolean }) {
  const Comp = asChild ? Slot.Root : "span"

  return (
    <Comp
      data-slot="badge"
      data-variant={variant}
      className={cn(badgeVariants({ variant }), className)}
      {...props}
    />
  )
}

export { Badge, badgeVariants }
