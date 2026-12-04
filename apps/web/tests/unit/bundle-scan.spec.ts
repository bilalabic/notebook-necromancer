// Covers web-panel R2, R5: a built panel ships no server-only secret to the browser. When
// apps/web/.next/static exists (after `next build`), no file in it contains the value of
// SUPABASE_SERVICE_ROLE_KEY or ORCID_CLIENT_SECRET (when set) or either variable name.
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

import { expect, test } from "@playwright/test";

const STATIC_DIR = resolve(__dirname, "../../.next/static");

const SECRET_NAMES = ["SUPABASE_SERVICE_ROLE_KEY", "ORCID_CLIENT_SECRET"] as const;

/** Values worth scanning for: set and long enough that a hit is not a coincidence. */
function secretValues(): { name: string; value: string }[] {
  const found: { name: string; value: string }[] = [];
  for (const name of SECRET_NAMES) {
    const value = process.env[name];
    if (value && value.length >= 8) found.push({ name, value });
  }
  return found;
}

function* walk(dir: string): Generator<string> {
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) yield* walk(path);
    else yield path;
  }
}

test.describe("Covers web-panel R2, R5: no server secret in the browser bundle", () => {
  test.skip(!existsSync(STATIC_DIR), "apps/web/.next/static does not exist; run `next build` first");

  test("no file under .next/static holds a secret value or a secret variable name", () => {
    const values = secretValues();
    const hits: string[] = [];
    let scanned = 0;
    for (const file of walk(STATIC_DIR)) {
      const text = readFileSync(file, "latin1");
      scanned += 1;
      for (const name of SECRET_NAMES) {
        if (text.includes(name)) hits.push(`${relative(STATIC_DIR, file)}: name ${name}`);
      }
      for (const { name, value } of values) {
        if (text.includes(value)) hits.push(`${relative(STATIC_DIR, file)}: value of ${name}`);
      }
    }
    expect(scanned).toBeGreaterThan(0);
    expect(hits).toEqual([]);
  });
});
