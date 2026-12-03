import * as React from "react"
import { cva, type VariantProps } from "class-variance-authority"
import { cn } from "cn"
import { Slot } from "radix-ui"

/**
 * One primary style (ink fill, verdigris on hover), outlined secondary actions, quiet ghost.
 * Hover changes colour only; press sinks 1px; focus uses the global instant outline.
 * A disabled button gets a dashed edge so it differs from an enabled one without colour.
 */
const buttonVariants = cva(
  "group/button inline-flex shrink-0 items-center justify-center gap-2 rounded-md border border-transparent text-sm font-medium whitespace-nowrap select-none transition-[color,background-color,border-color,transform] duration-150 active:translate-y-px motion-reduce:active:translate-y-0 disabled:pointer-events-none disabled:border-dashed disabled:border-rule-strong disabled:bg-transparent disabled:text-ink-soft aria-invalid:border-rose [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default: "bg-ink text-ground hover:bg-verdigris",
        outline:
          "border-rule-strong bg-transparent text-ink hover:border-ink hover:bg-ink/10 aria-expanded:border-ink aria-expanded:bg-ink/10 aria-pressed:border-verdigris aria-pressed:text-verdigris",
        secondary: "border-rule bg-surface text-ink hover:border-rule-strong hover:bg-raised",
        ghost: "text-ink hover:bg-ink/10 aria-expanded:bg-ink/10",
        destructive: "border-rose bg-transparent text-rose hover:bg-rose/10",
        link: "text-ink underline decoration-rule-strong decoration-1 underline-offset-4 hover:decoration-ink data-[variant=link]:h-auto data-[variant=link]:rounded-none data-[variant=link]:px-0",
      },
      size: {
        default: "h-10 px-4",
        xs: "h-8 px-2.5 text-xs [&_svg:not([class*='size-'])]:size-3.5",
        sm: "h-9 px-3",
        lg: "h-11 px-5",
        icon: "size-10",
        "icon-xs": "size-8 [&_svg:not([class*='size-'])]:size-3.5",
        "icon-sm": "size-9",
        "icon-lg": "size-11",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  }
)

function Button({
  className,
  variant = "default",
  size = "default",
  asChild = false,
  ...props
}: React.ComponentProps<"button"> &
  VariantProps<typeof buttonVariants> & {
    asChild?: boolean
  }) {
  const Comp = asChild ? Slot.Root : "button"

  return (
    <Comp
      data-slot="button"
      data-variant={variant}
      data-size={size}
      className={cn(buttonVariants({ variant, size, className }))}
      {...props}
    />
  )
}

export { Button, buttonVariants }
