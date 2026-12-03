// Covers web-panel R5.1, R17.1, R19.1 (scaffold smoke test: the unit project runs).
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { expect, test } from "@playwright/test";

type PackageJson = {
  scripts: Record<string, string>;
  dependencies: Record<string, string>;
};

const EXACT = /^\d+\.\d+\.\d+$/;

test.describe("Covers web-panel R5.1: scaffold smoke", () => {
  test("the unit project runs TypeScript without a browser", () => {
    expect(1 + 1).toBe(2);
  });

  test("the test script and the Supabase dependencies are exact pins", () => {
    const pkg = JSON.parse(
      readFileSync(resolve(__dirname, "../../package.json"), "utf8"),
    ) as PackageJson;
    expect(pkg.scripts.test).toBe("playwright test");
    expect(pkg.dependencies["@supabase/supabase-js"]).toMatch(EXACT);
    expect(pkg.dependencies["@supabase/ssr"]).toMatch(EXACT);
    expect(pkg.dependencies["server-only"]).toMatch(EXACT);
  });
});
