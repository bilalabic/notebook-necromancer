import { Suspense } from "react";
import type { Metadata, Viewport } from "next";
import { Literata, Spline_Sans_Mono } from "next/font/google";
import "./globals.css";
import { EngineBanner } from "@/components/common/EngineBanner";
import { MotionProvider } from "@/components/common/MotionProvider";
import { SiteFooter } from "@/components/common/SiteFooter";
import { SiteHeader } from "@/components/common/SiteHeader";
import { Toaster } from "@/components/ui/sonner";

/** Literata, variable in weight and optical size, for titles, text and UI. */
const literata = Literata({
  variable: "--font-literata",
  subsets: ["latin"],
  axes: ["opsz"],
  display: "swap",
});

/** Spline Sans Mono, the one code face: identifiers, paths, accession numbers, diffs. */
const splineMono = Spline_Sans_Mono({
  variable: "--font-spline-mono",
  subsets: ["latin"],
  display: "swap",
});

export const metadata: Metadata = {
  title: {
    default: "Notebook Necromancer",
    template: "%s | Notebook Necromancer",
  },
  description:
    "Notebook Necromancer keeps watching the code and data published with scientific papers. It re-runs notebooks in a sandbox, tries plumbing fixes and reports what it tried.",
};

export const viewport: Viewport = {
  colorScheme: "dark",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`dark ${literata.variable} ${splineMono.variable}`}>
      <body className="flex min-h-dvh flex-col">
        <MotionProvider>
          <a className="skip-link" href="#main">
            Skip to the content
          </a>
          <Suspense fallback={null}>
            <EngineBanner />
          </Suspense>
          <SiteHeader />
          <main id="main" tabIndex={-1} className="flex-1 outline-none">
            {children}
          </main>
          <SiteFooter />
          <Toaster position="bottom-right" />
        </MotionProvider>
      </body>
    </html>
  );
}
