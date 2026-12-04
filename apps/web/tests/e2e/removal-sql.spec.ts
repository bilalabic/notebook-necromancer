import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient, anonClient, signInAs } from "./helpers";
import { SEED_ENGINE, SEED_OWNER_ORCID, seedUserOf } from "./seed";

type PsqlResult = { ok: boolean; stdout: string; stderr: string };

let cachedDockerContainer: string | null | undefined;

function findSupabaseDbContainer(): string | null {
  if (cachedDockerContainer !== undefined) return cachedDockerContainer;
  try {
    const raw = execFileSync(
      "docker",
      ["ps", "--filter", "name=supabase_db_", "--format", "{{.Names}}"],
      { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] },
    ).trim();
    const names = raw
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    cachedDockerContainer =
      names.find((name) => name === "supabase_db_notebook-necromancer") ?? names[0] ?? null;
  } catch {
    cachedDockerContainer = null;
  }
  return cachedDockerContainer;
}

function runSql(statement: string): PsqlResult {
  const dbUrl =
    process.env.SUPABASE_DB_URL ??
    process.env.DB_URL ??
    "postgresql://postgres:postgres@127.0.0.1:54322/postgres";
  const psqlArgs = ["-v", "ON_ERROR_STOP=1", "-Atq", "-X", "-f", "-"];

  try {
    const stdout = execFileSync("psql", [dbUrl, ...psqlArgs], {
      input: `${statement}\n`,
      encoding: "utf8",
      stdio: ["pipe", "pipe", "pipe"],
    });
    return { ok: true, stdout: stdout.trim(), stderr: "" };
  } catch (err: unknown) {
    const error = err as NodeJS.ErrnoException & { stdout?: string; stderr?: string };
    if (error.code !== "ENOENT") {
      return {
        ok: false,
        stdout: (error.stdout ?? "").trim(),
        stderr: (error.stderr ?? error.message ?? "").trim(),
      };
    }
  }

  const container = findSupabaseDbContainer();
  if (!container) {
    throw new Error(
      "Neither `psql` nor a running local `supabase_db_*` Docker container is available for SQL checks.",
    );
  }

  try {
    const stdout = execFileSync(
      "docker",
      ["exec", "-i", container, "psql", "-U", "postgres", "-d", "postgres", ...psqlArgs],
      {
        input: `${statement}\n`,
        encoding: "utf8",
        stdio: ["pipe", "pipe", "pipe"],
      },
    );
    return { ok: true, stdout: stdout.trim(), stderr: "" };
  } catch (err: unknown) {
    const error = err as NodeJS.ErrnoException & { stdout?: string; stderr?: string };
    return {
      ok: false,
      stdout: (error.stdout ?? "").trim(),
      stderr: (error.stderr ?? error.message ?? "").trim(),
    };
  }
}

test.describe("Covers web-panel R10, R10.10: removal_requests SQL rules, request_removal and transitions", () => {
  test("author ORCID gives accepted_author immediately, others give pending, contact is required and rate limit stops the 6th unsigned request", async () => {
    const admin = adminClient();
    const anon = anonClient();
    const owner = seedUserOf("owner");
    const other = seedUserOf("other");

    const authorPaperId = randomUUID();
    const nonAuthorPaperId = randomUUID();
    const rateLimitPaperId = randomUUID();
    const createdPaperIds = [authorPaperId, nonAuthorPaperId, rateLimitPaperId];

    try {
      const papersInsert = await admin.from("papers").insert([
        {
          id: authorPaperId,
          doi: `10.0000/rem-sql-author-${authorPaperId.slice(0, 8)}`,
          title: "Synthetic Removal SQL Author Paper",
          confidential: false,
        },
        {
          id: nonAuthorPaperId,
          doi: `10.0000/rem-sql-other-${nonAuthorPaperId.slice(0, 8)}`,
          title: "Synthetic Removal SQL Non-Author Paper",
          confidential: false,
        },
        {
          id: rateLimitPaperId,
          doi: `10.0000/rem-sql-rate-${rateLimitPaperId.slice(0, 8)}`,
          title: "Synthetic Removal SQL Rate Limit Paper",
          confidential: false,
        },
      ]);
      expect(papersInsert.error).toBeNull();

      const authorInsert = await admin.from("authorships").insert({
        paper_id: authorPaperId,
        position: 1,
        author_name: "Synthetic Verified Author",
        orcid: SEED_OWNER_ORCID,
      });
      expect(authorInsert.error).toBeNull();

      // Verified author with matching ORCID -> accepted_author immediately, no contact e-mail needed (R10.4).
      const authorOutcome = await admin.rpc("request_removal", {
        p: authorPaperId,
        requester: owner.id,
        contact: null,
        ip_hash: `rem-sql-author-ip-${randomUUID()}`,
      });
      expect(authorOutcome.error).toBeNull();
      expect(authorOutcome.data).toBe("accepted_author");
      expect((await anon.rpc("is_public_paper", { p: authorPaperId })).data).toBe(false);
      expect((await anon.rpc("public_paper", { p: authorPaperId })).data).toBeNull();
      expect((await anon.rpc("public_badge", { p: authorPaperId })).data).toBeNull();

      // Contact e-mail is required for unsigned and non-author requesters (R10.5).
      const unsignedNoContact = await admin.rpc("request_removal", {
        p: nonAuthorPaperId,
        requester: null,
        contact: null,
        ip_hash: `rem-sql-nocontact-1-${randomUUID()}`,
      });
      expect(unsignedNoContact.error?.code).toBe("23514");

      const unsignedBlankContact = await admin.rpc("request_removal", {
        p: nonAuthorPaperId,
        requester: null,
        contact: "   ",
        ip_hash: `rem-sql-nocontact-2-${randomUUID()}`,
      });
      expect(unsignedBlankContact.error?.code).toBe("23514");

      const nonAuthorNoContact = await admin.rpc("request_removal", {
        p: nonAuthorPaperId,
        requester: other.id,
        contact: null,
        ip_hash: `rem-sql-nocontact-3-${randomUUID()}`,
      });
      expect(nonAuthorNoContact.error?.code).toBe("23514");

      // Non-author signed-in requester with contact -> pending; paper stays public.
      const nonAuthorPending = await admin.rpc("request_removal", {
        p: nonAuthorPaperId,
        requester: other.id,
        contact: "non-author@example.test",
        ip_hash: `rem-sql-other-ip-${randomUUID()}`,
      });
      expect(nonAuthorPending.error).toBeNull();
      expect(nonAuthorPending.data).toBe("pending");
      expect((await anon.rpc("is_public_paper", { p: nonAuthorPaperId })).data).toBe(true);

      // Confidential or unknown paper -> not_found, stores no row.
      const confOutcome = await admin.rpc("request_removal", {
        p: SEED_ENGINE.submissionPaperId,
        requester: null,
        contact: "probe@example.test",
        ip_hash: `rem-sql-conf-ip-${randomUUID()}`,
      });
      expect(confOutcome.error).toBeNull();
      expect(confOutcome.data).toBe("not_found");

      // Rate limit: 5 unsigned requests per IP hash per day succeed; 6th returns rate_limited with no 6th row (R10.9).
      const rateIpHash = `rem-sql-rate-ip-${randomUUID()}`;
      for (let i = 1; i <= 5; i += 1) {
        const res = await admin.rpc("request_removal", {
          p: rateLimitPaperId,
          requester: null,
          contact: `rate-${i}@example.test`,
          ip_hash: rateIpHash,
        });
        expect(res.error, `unsigned attempt ${i}`).toBeNull();
        expect(res.data, `unsigned attempt ${i}`).toBe("pending");
      }

      const sixth = await admin.rpc("request_removal", {
        p: rateLimitPaperId,
        requester: null,
        contact: "rate-6@example.test",
        ip_hash: rateIpHash,
      });
      expect(sixth.error).toBeNull();
      expect(sixth.data).toBe("rate_limited");

      const storedForRateIp = await admin
        .from("removal_requests")
        .select("id")
        .eq("ip_hash", rateIpHash);
      expect(storedForRateIp.error).toBeNull();
      expect(storedForRateIp.data).toHaveLength(5);

      // A different IP hash is unaffected by the first IP hash's limit.
      const otherIp = await admin.rpc("request_removal", {
        p: rateLimitPaperId,
        requester: null,
        contact: "other-ip@example.test",
        ip_hash: `rem-sql-other-rate-ip-${randomUUID()}`,
      });
      expect(otherIp.error).toBeNull();
      expect(otherIp.data).toBe("pending");
    } finally {
      await admin.from("removal_requests").delete().in("paper_id", createdPaperIds);
      await admin.from("authorships").delete().in("paper_id", createdPaperIds);
      await admin.from("papers").delete().in("id", createdPaperIds);
    }
  });

  test("rpc('request_removal') is refused for anon and authenticated, and non-operators cannot read others' or update removal_requests (R4.10, R10.7, R10.10)", async () => {
    const admin = adminClient();
    const anon = anonClient();
    const owner = seedUserOf("owner");
    const other = seedUserOf("other");
    const operator = seedUserOf("operator");

    const { client: ownerClient } = await signInAs(owner);
    const { client: otherClient } = await signInAs(other);
    const { client: operatorClient } = await signInAs(operator);

    const paperId = randomUUID();
    try {
      expect(
        (
          await admin.from("papers").insert({
            id: paperId,
            doi: `10.0000/rem-sql-acl-${paperId.slice(0, 8)}`,
            title: "Synthetic Removal SQL ACL Paper",
            confidential: false,
          })
        ).error,
      ).toBeNull();

      // Direct RPC call to request_removal is refused for anon and every authenticated role (R10.10).
      const payload = {
        p: paperId,
        requester: owner.id,
        contact: "spoof@example.test",
        ip_hash: "spoof-hash",
      };
      expect((await anon.rpc("request_removal", payload)).error?.code).toBe("42501");
      expect((await ownerClient.rpc("request_removal", payload)).error?.code).toBe("42501");
      expect((await otherClient.rpc("request_removal", payload)).error?.code).toBe("42501");
      expect((await operatorClient.rpc("request_removal", payload)).error?.code).toBe("42501");

      // Seed one pending request owned by `other` so we can verify RLS and privilege enforcement.
      const { data: reqRow, error: reqErr } = await admin
        .from("removal_requests")
        .insert({
          paper_id: paperId,
          requester_user_id: other.id,
          contact_email: "other-acl@example.test",
          ip_hash: `rem-sql-acl-ip-${randomUUID()}`,
          status: "pending",
        })
        .select("id")
        .single();
      expect(reqErr).toBeNull();
      const reqId = String(reqRow!.id);

      // anon gets 42501 on every operation on removal_requests (R4.10).
      expect((await anon.from("removal_requests").select("*").limit(1)).error?.code).toBe("42501");
      expect(
        (
          await anon.from("removal_requests").insert({
            paper_id: paperId,
            contact_email: "anon@example.test",
            ip_hash: "anon-hash",
            status: "pending",
          })
        ).error?.code,
      ).toBe("42501");
      expect(
        (
          await anon
            .from("removal_requests")
            .update({ status: "accepted_operator" })
            .eq("id", reqId)
        ).error?.code,
      ).toBe("42501");
      expect((await anon.from("removal_requests").delete().eq("id", reqId)).error?.code).toBe(
        "42501",
      );

      // No authenticated user (including operators) may directly INSERT or DELETE removal_requests.
      for (const client of [ownerClient, otherClient, operatorClient]) {
        expect(
          (
            await client.from("removal_requests").insert({
              paper_id: paperId,
              requester_user_id: owner.id,
              contact_email: "direct@example.test",
              ip_hash: "direct-hash",
              status: "accepted_author",
            })
          ).error?.code,
        ).toBe("42501");
        expect((await client.from("removal_requests").delete().eq("id", reqId)).error?.code).toBe(
          "42501",
        );
      }

      // RLS visibility: requester (`other`) and `operator` see the row; unrelated `owner` does not.
      expect(
        (await ownerClient.from("removal_requests").select("id").eq("id", reqId)).data ?? [],
      ).toEqual([]);
      expect(
        (await otherClient.from("removal_requests").select("id").eq("id", reqId)).data,
      ).toEqual([{ id: reqId }]);
      expect(
        (await operatorClient.from("removal_requests").select("id").eq("id", reqId)).data,
      ).toEqual([{ id: reqId }]);

      // Non-operator update (even by the requester) is refused / modifies 0 rows (R10.7).
      const otherUpdate = await otherClient
        .from("removal_requests")
        .update({ status: "accepted_operator", decided_at: new Date().toISOString(), decided_by: other.id })
        .eq("id", reqId)
        .select("id");
      expect(otherUpdate.data ?? []).toEqual([]);

      // Unpermitted column update (even by an operator) fails with 42501.
      const opBadColumn = await operatorClient
        .from("removal_requests")
        .update({ contact_email: "tampered@example.test" })
        .eq("id", reqId);
      expect(opBadColumn.error?.code).toBe("42501");

      // Status stays pending.
      const stillPending = await admin
        .from("removal_requests")
        .select("status")
        .eq("id", reqId)
        .single();
      expect(stillPending.data?.status).toBe("pending");
    } finally {
      await admin.from("removal_requests").delete().eq("paper_id", paperId);
      await admin.from("papers").delete().eq("id", paperId);
    }
  });

  test("only pending -> accepted_operator or pending -> rejected transitions are permitted (R10.6, R10.7)", async () => {
    const admin = adminClient();
    const anon = anonClient();
    const operator = seedUserOf("operator");
    const other = seedUserOf("other");
    const { client: operatorClient } = await signInAs(operator);

    const acceptPaperId = randomUUID();
    const rejectPaperId = randomUUID();
    const authorPaperId = randomUUID();
    const createdPaperIds = [acceptPaperId, rejectPaperId, authorPaperId];

    try {
      expect(
        (
          await admin.from("papers").insert([
            {
              id: acceptPaperId,
              doi: `10.0000/rem-sql-tr-acc-${acceptPaperId.slice(0, 8)}`,
              title: "Synthetic Transition Accept Paper",
              confidential: false,
            },
            {
              id: rejectPaperId,
              doi: `10.0000/rem-sql-tr-rej-${rejectPaperId.slice(0, 8)}`,
              title: "Synthetic Transition Reject Paper",
              confidential: false,
            },
            {
              id: authorPaperId,
              doi: `10.0000/rem-sql-tr-aut-${authorPaperId.slice(0, 8)}`,
              title: "Synthetic Transition Author Paper",
              confidential: false,
            },
          ])
        ).error,
      ).toBeNull();

      const inserted = await admin
        .from("removal_requests")
        .insert([
          {
            paper_id: acceptPaperId,
            contact_email: "tr-accept@example.test",
            ip_hash: `tr-acc-${randomUUID()}`,
            status: "pending",
          },
          {
            paper_id: rejectPaperId,
            contact_email: "tr-reject@example.test",
            ip_hash: `tr-rej-${randomUUID()}`,
            status: "pending",
          },
          {
            paper_id: authorPaperId,
            requester_user_id: seedUserOf("owner").id,
            ip_hash: `tr-aut-${randomUUID()}`,
            status: "accepted_author",
            decided_at: new Date().toISOString(),
            decided_by: seedUserOf("owner").id,
          },
        ])
        .select("id, paper_id");
      expect(inserted.error).toBeNull();
      const byPaper = new Map((inserted.data ?? []).map((row) => [row.paper_id, String(row.id)]));
      const acceptReqId = byPaper.get(acceptPaperId)!;
      const rejectReqId = byPaper.get(rejectPaperId)!;
      const authorReqId = byPaper.get(authorPaperId)!;

      // Disallowed transition pending -> accepted_author is rejected for both operator and service_role.
      const opToAuthor = await operatorClient
        .from("removal_requests")
        .update({ status: "accepted_author" })
        .eq("id", acceptReqId);
      expect(opToAuthor.error).not.toBeNull();

      const adminToAuthor = await admin
        .from("removal_requests")
        .update({ status: "accepted_author" })
        .eq("id", acceptReqId);
      expect(adminToAuthor.error?.code).toBe("23514");

      // Operator cannot forge decided_by = another user.
      const forgedDecider = await operatorClient
        .from("removal_requests")
        .update({ status: "accepted_operator", decided_by: other.id })
        .eq("id", acceptReqId);
      expect(forgedDecider.error?.code).toBe("42501");

      // Allowed transition: pending -> accepted_operator hides paper immediately (R10.6).
      const acceptRes = await operatorClient
        .from("removal_requests")
        .update({
          status: "accepted_operator",
          decided_at: new Date().toISOString(),
          decided_by: operator.id,
        })
        .eq("id", acceptReqId)
        .select("status")
        .single();
      expect(acceptRes.error).toBeNull();
      expect(acceptRes.data?.status).toBe("accepted_operator");
      expect((await anon.rpc("is_public_paper", { p: acceptPaperId })).data).toBe(false);

      // Allowed transition: pending -> rejected keeps paper public (R10.6).
      const rejectRes = await operatorClient
        .from("removal_requests")
        .update({
          status: "rejected",
          decided_at: new Date().toISOString(),
          decided_by: operator.id,
        })
        .eq("id", rejectReqId)
        .select("status")
        .single();
      expect(rejectRes.error).toBeNull();
      expect(rejectRes.data?.status).toBe("rejected");
      expect((await anon.rpc("is_public_paper", { p: rejectPaperId })).data).toBe(true);

      // Terminal states cannot transition again (enforced by DB trigger even for service_role).
      for (const [id, nextStatus] of [
        [acceptReqId, "pending"],
        [acceptReqId, "rejected"],
        [rejectReqId, "pending"],
        [rejectReqId, "accepted_operator"],
        [authorReqId, "pending"],
        [authorReqId, "rejected"],
      ] as const) {
        const res = await admin
          .from("removal_requests")
          .update({ status: nextStatus })
          .eq("id", id);
        expect(res.error?.code, `${id} -> ${nextStatus}`).toBe("23514");
      }

      // Verify function metadata and privilege boundary directly in pg_proc.
      const procCheck = runSql(
        "SELECT (" +
          "SELECT prosecdef AND 'search_path=pg_catalog, public, pg_temp' = ANY(proconfig) " +
          "AND has_function_privilege('service_role', oid, 'EXECUTE') " +
          "AND NOT has_function_privilege('public', oid, 'EXECUTE') " +
          "AND NOT has_function_privilege('anon', oid, 'EXECUTE') " +
          "AND NOT has_function_privilege('authenticated', oid, 'EXECUTE') " +
          "FROM pg_proc WHERE oid = 'public.request_removal(uuid, uuid, text, text)'::regprocedure" +
          "), (" +
          "SELECT prosecdef AND 'search_path=pg_catalog, public, pg_temp' = ANY(proconfig) " +
          "AND NOT has_function_privilege('public', oid, 'EXECUTE') " +
          "AND NOT has_function_privilege('anon', oid, 'EXECUTE') " +
          "AND NOT has_function_privilege('authenticated', oid, 'EXECUTE') " +
          "FROM pg_proc WHERE oid = 'public.guard_removal_status_transition()'::regprocedure" +
          ")",
      );
      expect(procCheck.ok, procCheck.stderr).toBe(true);
      expect(procCheck.stdout).toBe("t|t");
    } finally {
      await admin.from("removal_requests").delete().in("paper_id", createdPaperIds);
      await admin.from("papers").delete().in("id", createdPaperIds);
    }
  });
});
