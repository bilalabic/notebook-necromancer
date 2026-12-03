import { existsSync } from "node:fs";
import { resolve } from "node:path";

import { defineConfig, devices } from "@playwright/test";

// One runner for both kinds of test (web-panel design.md, Decisions 4):
//   unit: pure TypeScript checks, no browser is launched.
//   e2e:  Chromium against the local Supabase stack and the built panel.
const baseURL = process.env.NEXT_PUBLIC_SITE_URL || "http://localhost:3000";

// The e2e harness (a later step) writes tests/e2e/global-setup.ts; use it once it exists.
const globalSetupPath = resolve(__dirname, "tests/e2e/global-setup.ts");

export default defineConfig({
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  globalSetup: existsSync(globalSetupPath) ? globalSetupPath : undefined,
  projects: [
    {
      name: "unit",
      testDir: "./tests/unit",
    },
    {
      name: "e2e",
      testDir: "./tests/e2e",
      use: { ...devices["Desktop Chrome"], baseURL },
    },
  ],
});
