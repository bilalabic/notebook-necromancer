import { cn } from "cn"

/** Placeholder block. It breathes in opacity only; reduced motion holds it still. */
function Skeleton({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="skeleton"
      aria-hidden="true"
      className={cn("skeleton rounded-sm bg-raised", className)}
      {...props}
    />
  )
}

export { Skeleton }
