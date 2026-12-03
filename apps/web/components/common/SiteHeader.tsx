import Link from "next/link";
import type { NavItem } from "@/lib/types";
import { LabelGlyph } from "@/components/status/StatusBadge";
import { SiteNav } from "@/components/common/SiteNav";

const NAV: NavItem[] = [
  { href: "/explore", label: "Board" },
  { href: "/targets/new", label: "Add a target" },
];

export function SiteHeader() {
  return (
    <header className="border-b border-rule">
      <div className="wrap flex min-h-14 flex-wrap items-center justify-between gap-x-6 gap-y-0 py-1">
        <Link href="/" className="inline-flex min-h-11 items-center gap-2.5 text-lg font-semibold text-ink">
          Notebook Necromancer
          <LabelGlyph glyph="beat" size="md" className="text-verdigris" />
        </Link>
        <SiteNav items={NAV} />
      </div>
    </header>
  );
}
