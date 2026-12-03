// Global setup of the e2e project (web-panel design.md, Testing strategy).
//
// Starts the fake ORCID server and seeds the local Supabase stack. Playwright's globalSetup is a
// top-level setting, so it also runs for the unit project; the unit project needs none of this
// and must stay cheap. skipsE2e() therefore returns early, before any network access, when the
// command line selects only the unit project (--project without e2e, or file filters that all
// point into tests/unit).
import { randomBytes } from "node:crypto";

import { DEFAULT_FAKE_ORCID_PORT, startFakeOrcid } from "./fakes/orcid-server";
import { e2eEnv } from "./helpers";
import { newSeedPassword, seedAll } from "./seed";

/** True when this run cannot include any e2e test. */
export function skipsE2e(argv: readonly string[]): boolean {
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
    } else if (!arg.startsWith("-") && arg !== "test") {
      files.push(arg);
    }
  }
  if (projects.length > 0) return !projects.includes("e2e");
  const inUnit = /(^|[\\/])tests[\\/]unit([\\/]|$)/;
  return files.length > 0 && files.every((file) => inUnit.test(file));
}

function fakePort(): number {
  const base = process.env.ORCID_BASE_URL;
  if (base) {
    const port = Number(new URL(base).port);
    if (port > 0) return port;
  }
  return Number(process.env.ORCID_FAKE_PORT) || DEFAULT_FAKE_ORCID_PORT;
}

async function assertStackUp(): Promise<void> {
  const env = e2eEnv();
  const checks: [string, string][] = [
    ["Supabase auth", `${env.supabaseUrl}/auth/v1/health`],
    ["Mailpit", `${env.mailpitUrl}/api/v1/info`],
  ];
  for (const [name, url] of checks) {
    const response = await fetch(url, { headers: { apikey: env.anonKey } }).catch(() => null);
    if (!response || !response.ok) {
      throw new Error(`${name} is not reachable at ${url}; run \`supabase start\` first.`);
    }
  }
}

export default async function globalSetup(): Promise<() => Promise<void>> {
  if (skipsE2e(process.argv)) return async () => {};

  process.env.E2E_SEED_PASSWORD ||= newSeedPassword();
  process.env.REMOVAL_IP_SALT ||= randomBytes(16).toString("hex");

  const orcid = await startFakeOrcid({ port: fakePort() });
  // The panel and the workers read the fake as their ORCID endpoint.
  process.env.ORCID_BASE_URL = orcid.baseUrl;
  process.env.ORCID_CLIENT_ID ||= "APP-FAKE-E2E";
  process.env.ORCID_CLIENT_SECRET ||= "fake-e2e-secret";

  try {
    await assertStackUp();
    await seedAll();
  } catch (error) {
    await orcid.close();
    throw error;
  }
  return async () => {
    await orcid.close();
  };
}
