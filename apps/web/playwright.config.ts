import { existsSync } from "node:fs";
import { resolve } from "node:path";

import { defineConfig, devices } from "@playwright/test";

// One runner for both kinds of test (web-panel design.md, Decisions 4):
//   unit: pure TypeScript checks, no browser is launched and no web server is started.
//   e2e:  Chromium against the local Supabase stack and the built panel (`next start`).
const baseURL = (process.env.NEXT_PUBLIC_SITE_URL || "http://localhost:3000").replace(/\/+$/, "");

// The e2e harness writes tests/e2e/global-setup.ts; use it once it exists.
const globalSetupPath = resolve(__dirname, "tests/e2e/global-setup.ts");

const FLAGS_WITH_VALUE = new Set([
  "--config",
  "-c",
  "--grep",
  "-g",
  "--grep-invert",
  "--max-failures",
  "--output",
  "--repeat-each",
  "--reporter",
  "--retries",
  "--shard",
  "--timeout",
  "--workers",
  "-j",
]);

/** True when this Playwright invocation can execute the `e2e` project and therefore needs Next.js. */
function needsWebServer(argv: readonly string[]): boolean {
  const args = argv.slice(2);
  const projects: string[] = [];
  const files: string[] = [];

  for (let i = 0; i < args.length; i += 1) {
    const arg = args[i];
    if (arg === "--project" || arg === "-p") {
      i += 1;
      while (i < args.length && !args[i].startsWith("-")) projects.push(args[i++]);
      i -= 1;
    } else if (arg.startsWith("--project=")) {
      projects.push(arg.slice("--project=".length));
    } else if (FLAGS_WITH_VALUE.has(arg)) {
      i += 1;
    } else if (!arg.startsWith("-") && arg !== "test") {
      files.push(arg);
    }
  }

  if (projects.length > 0) return projects.includes("e2e");
  const inUnit = /(^|[\\/])tests[\\/]unit([\\/]|$)/;
  if (files.length > 0 && files.every((file) => inUnit.test(file))) return false;
  return true;
}

function portOf(url: string): string {
  try {
    const parsed = new URL(url);
    return parsed.port || (parsed.protocol === "https:" ? "443" : "80");
  } catch {
    return "3000";
  }
}

const fakeOrcidPort = process.env.ORCID_FAKE_PORT || "4010";

export default defineConfig({
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  globalSetup: existsSync(globalSetupPath) ? globalSetupPath : undefined,
  webServer: needsWebServer(process.argv)
    ? {
        command: "npm run start",
        url: baseURL,
        cwd: __dirname,
        reuseExistingServer: !process.env.CI,
        timeout: 60_000,
        env: {
          PORT: portOf(baseURL),
          NEXT_PUBLIC_SITE_URL: baseURL,
          ORCID_BASE_URL: process.env.ORCID_BASE_URL || `http://127.0.0.1:${fakeOrcidPort}`,
          ORCID_CLIENT_ID: process.env.ORCID_CLIENT_ID || "APP-FAKE-E2E",
          ORCID_CLIENT_SECRET: process.env.ORCID_CLIENT_SECRET || "fake-e2e-secret",
          REMOVAL_IP_SALT: process.env.REMOVAL_IP_SALT || "local-e2e-removal-salt",
        },
      }
    : undefined,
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
