import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient, anonClient, signInAs } from "./helpers";
import { SEED_OWNER_ORCID, SEED_PANEL, SEED_USER_KEYS, seedUserOf } from "./seed";

const PANEL_TABLES: readonly {
  name: string;
  key: string;
  sampleInsert: Record<string, unknown>;
  sampleUpdate: Record<string, unknown>;
}[] = [
  {
    name: "users",
    key: "id",
    sampleInsert: { id: "00000000-0000-4000-8000-000000000901", sign_in_method: "email" },
    sampleUpdate: { is_operator: true },
  },
  {
    name: "channel_destinations",
    key: "id",
    sampleInsert: {
      owner_id: "00000000-0000-4000-8000-0000000000a1",
      channel: "telegram",
      value: "123456",
    },
    sampleUpdate: { value: "654321" },
  },
  {
    name: "journal_spaces",
    key: "id",
    sampleInsert: { name: "Synthetic Unauthorized Space" },
    sampleUpdate: { name: "Renamed" },
  },
  {
    name: "journal_space_editors",
    key: "space_id",
    sampleInsert: {
      space_id: SEED_PANEL.journalSpaceId,
      user_id: "00000000-0000-4000-8000-0000000000a2",
    },
    sampleUpdate: { added_at: "2026-12-05T00:00:00Z" },
  },
  {
    name: "targets",
    key: "id",
    sampleInsert: {
      owner_id: "00000000-0000-4000-8000-0000000000a1",
      type: "paper",
      identifier: "10.0000/anon-attempt",
    },
    sampleUpdate: { link_frequency: "daily" },
  },
  {
    name: "subunit_approvals",
    key: "target_id",
    sampleInsert: {
      target_id: SEED_PANEL.ownerPaperTargetId,
      decision: "approved",
      decided_by: "00000000-0000-4000-8000-0000000000a1",
    },
    sampleUpdate: { decision: "rejected" },
  },
];

const TRIGGER_FUNCTIONS = [
  "handle_new_auth_user",
  "guard_is_operator",
  "apply_subunit_decision",
] as const;

const FORBIDDEN_DUE_COLUMNS = [
  "next_due_at",
  "last_run_at",
  "last_completed_at",
  "due_at",
  "next_run_at",
  "link_next_due_at",
  "code_next_due_at",
] as const;

test.describe("Covers web-panel R4: panel tables, defaults, unique keys and triggers", () => {
  test("auth.users insert trigger creates public.users rows with expected defaults", async () => {
    const admin = adminClient();
    for (const key of SEED_USER_KEYS) {
      const user = seedUserOf(key);
      const { data, error } = await admin.from("users").select("*").eq("id", user.id).single();
      expect(error).toBeNull();
      expect(data.sign_in_method).toBe("email");
      expect(data.is_operator).toBe(key === "operator");
      expect(data.orcid).toBe(key === "owner" ? SEED_OWNER_ORCID : null);
    }

    const tempId = randomUUID();
    const tempEmail = `trigger-${tempId}@seed.example.test`;
    try {
      const created = await admin.auth.admin.createUser({
        id: tempId,
        email: tempEmail,
        password: `Temp-${randomUUID()}`,
        email_confirm: true,
      });
      expect(created.error).toBeNull();

      const { data, error } = await admin.from("users").select("*").eq("id", tempId).single();
      expect(error).toBeNull();
      expect(data.id).toBe(tempId);
      expect(data.sign_in_method).toBe("email");
      expect(data.is_operator).toBe(false);
      expect(data.orcid).toBeNull();
    } finally {
      await admin.auth.admin.deleteUser(tempId);
    }

    const afterDelete = await admin.from("users").select("id").eq("id", tempId).maybeSingle();
    expect(afterDelete.error).toBeNull();
    expect(afterDelete.data).toBeNull();
  });

  test("users.orcid enforces uniqueness and ORCID format (R3.3)", async () => {
    const admin = adminClient();
    const other = seedUserOf("other");

    const duplicate = await admin
      .from("users")
      .update({ orcid: SEED_OWNER_ORCID })
      .eq("id", other.id);
    expect(duplicate.error?.code).toBe("23505");

    const malformed = await admin
      .from("users")
      .update({ orcid: "not-an-orcid" })
      .eq("id", other.id);
    expect(malformed.error?.code).toBe("23514");
  });

  test("targets defaults, generated confidential column and submission check constraint", async () => {
    const admin = adminClient();
    const owner = seedUserOf("owner");
    const editor = seedUserOf("editor");
    const insertedIds: string[] = [];

    try {
      const publicInsert = await admin
        .from("targets")
        .insert({
          owner_id: owner.id,
          type: "paper",
          identifier: `10.0000/schema-default-${randomUUID()}`,
        })
        .select("*")
        .single();
      expect(publicInsert.error).toBeNull();
      insertedIds.push(publicInsert.data.id);
      expect(publicInsert.data.active).toBe(true);
      expect(publicInsert.data.link_frequency).toBe("weekly");
      expect(publicInsert.data.code_frequency).toBe("monthly");
      expect(publicInsert.data.channel).toBeNull();
      expect(publicInsert.data.destination_id).toBeNull();
      expect(publicInsert.data.destination_last4).toBeNull();
      expect(publicInsert.data.journal_space_id).toBeNull();
      expect(publicInsert.data.submission_id).toBeNull();
      expect(publicInsert.data.confidential).toBe(false);

      const submissionTag = `SUB-SCHEMA-${randomUUID()}`;
      const submissionInsert = await admin
        .from("targets")
        .insert({
          owner_id: editor.id,
          type: "paper",
          identifier: submissionTag,
          journal_space_id: SEED_PANEL.journalSpaceId,
          submission_id: submissionTag,
        })
        .select("*")
        .single();
      expect(submissionInsert.error).toBeNull();
      insertedIds.push(submissionInsert.data.id);
      expect(submissionInsert.data.confidential).toBe(true);
      expect(submissionInsert.data.active).toBe(true);

      const spaceWithoutSubmission = await admin.from("targets").insert({
        owner_id: editor.id,
        type: "paper",
        identifier: `10.0000/missing-sub-${randomUUID()}`,
        journal_space_id: SEED_PANEL.journalSpaceId,
      });
      expect(spaceWithoutSubmission.error?.code).toBe("23514");

      const submissionWithoutSpace = await admin.from("targets").insert({
        owner_id: editor.id,
        type: "paper",
        identifier: `10.0000/missing-space-${randomUUID()}`,
        submission_id: `SUB-ORPHAN-${randomUUID()}`,
      });
      expect(submissionWithoutSpace.error?.code).toBe("23514");

      const directConfidentialWrite = await admin.from("targets").insert({
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/direct-conf-${randomUUID()}`,
        confidential: true,
      });
      expect(directConfidentialWrite.error).not.toBeNull();
    } finally {
      if (insertedIds.length > 0) {
        await admin.from("targets").delete().in("id", insertedIds);
      }
    }
  });

  test("targets has no due-time columns (R4.7)", async () => {
    const admin = adminClient();
    const { data, error } = await admin
      .from("targets")
      .select("*")
      .eq("id", SEED_PANEL.ownerPaperTargetId)
      .single();
    expect(error).toBeNull();

    const columns = Object.keys(data);
    for (const column of columns) {
      expect(column).not.toMatch(/due|last_run|next_run|last_completed/i);
    }
    for (const forbidden of FORBIDDEN_DUE_COLUMNS) {
      expect(columns).not.toContain(forbidden);
      const probe = await admin.from("targets").select(forbidden).limit(1);
      expect(probe.error).not.toBeNull();
    }
  });

  test("unique constraints on targets, journal_space_editors and subunit_approvals hold", async () => {
    const admin = adminClient();
    const owner = seedUserOf("owner");
    const editor = seedUserOf("editor");

    const dupOwnerTarget = await admin.from("targets").insert({
      owner_id: owner.id,
      type: "paper",
      identifier: SEED_PANEL.ownerPaperDoi,
    });
    expect(dupOwnerTarget.error?.code).toBe("23505");

    const dupSubmission = await admin.from("targets").insert({
      owner_id: owner.id,
      type: "paper",
      identifier: `10.0000/dup-sub-${randomUUID()}`,
      journal_space_id: SEED_PANEL.journalSpaceId,
      submission_id: SEED_PANEL.submissionId,
    });
    expect(dupSubmission.error?.code).toBe("23505");

    const dupApproval = await admin.from("subunit_approvals").insert({
      target_id: SEED_PANEL.ownerSubunitTargetId,
      decision: "rejected",
      decided_by: owner.id,
    });
    expect(dupApproval.error?.code).toBe("23505");

    const dupEditor = await admin.from("journal_space_editors").insert({
      space_id: SEED_PANEL.journalSpaceId,
      user_id: editor.id,
    });
    expect(dupEditor.error?.code).toBe("23505");

    const badChannel = await admin.from("journal_spaces").insert({
      name: "Synthetic Invalid Channel Space",
      channel: "email",
    });
    expect(badChannel.error?.code).toBe("23514");
  });

  test("apply_subunit_decision deactivates targets on rejection and keeps active on approval", async () => {
    const admin = adminClient();
    const owner = seedUserOf("owner");
    const insertedTargetIds: string[] = [];

    try {
      const rejectedTarget = await admin
        .from("targets")
        .insert({
          owner_id: owner.id,
          type: "sub_unit",
          identifier: `Synthetic Rejected Lab ${randomUUID()}`,
        })
        .select("id, active")
        .single();
      expect(rejectedTarget.error).toBeNull();
      expect(rejectedTarget.data).not.toBeNull();
      const rejectedId = rejectedTarget.data!.id as string;
      expect(rejectedTarget.data!.active).toBe(true);
      insertedTargetIds.push(rejectedId);

      const rejectInsert = await admin.from("subunit_approvals").insert({
        target_id: rejectedId,
        decision: "rejected",
        decided_by: owner.id,
      });
      expect(rejectInsert.error).toBeNull();

      const afterReject = await admin
        .from("targets")
        .select("active")
        .eq("id", rejectedId)
        .single();
      expect(afterReject.error).toBeNull();
      expect(afterReject.data?.active).toBe(false);

      const approvedTarget = await admin
        .from("targets")
        .insert({
          owner_id: owner.id,
          type: "sub_unit",
          identifier: `Synthetic Approved Lab ${randomUUID()}`,
        })
        .select("id, active")
        .single();
      expect(approvedTarget.error).toBeNull();
      expect(approvedTarget.data).not.toBeNull();
      const approvedId = approvedTarget.data!.id as string;
      insertedTargetIds.push(approvedId);

      const approveInsert = await admin.from("subunit_approvals").insert({
        target_id: approvedId,
        decision: "approved",
        decided_by: owner.id,
      });
      expect(approveInsert.error).toBeNull();

      const afterApprove = await admin
        .from("targets")
        .select("active")
        .eq("id", approvedId)
        .single();
      expect(afterApprove.error).toBeNull();
      expect(afterApprove.data?.active).toBe(true);
    } finally {
      if (insertedTargetIds.length > 0) {
        await admin.from("targets").delete().in("id", insertedTargetIds);
      }
    }
  });
});

test.describe("Covers web-panel R4, R10.10: base privileges, column limits and trigger execution", () => {
  test("anon gets a permission error on every panel table including channel_destinations", async () => {
    const anon = anonClient();
    const dummyId = "00000000-0000-4000-8000-0000000000a1";

    for (const table of PANEL_TABLES) {
      const sel = await anon.from(table.name).select("*").limit(1);
      expect(sel.error?.code, `anon SELECT on ${table.name}`).toBe("42501");

      const ins = await anon.from(table.name).insert(table.sampleInsert);
      expect(ins.error?.code, `anon INSERT on ${table.name}`).toBe("42501");

      const upd = await anon.from(table.name).update(table.sampleUpdate).eq(table.key, dummyId);
      expect(upd.error?.code, `anon UPDATE on ${table.name}`).toBe("42501");

      const del = await anon.from(table.name).delete().eq(table.key, dummyId);
      expect(del.error?.code, `anon DELETE on ${table.name}`).toBe("42501");
    }
  });

  test("authenticated cannot read or write channel_destinations (R8.8)", async () => {
    const owner = seedUserOf("owner");
    const { client } = await signInAs(owner);

    const sel = await client.from("channel_destinations").select("*").limit(1);
    expect(sel.error?.code).toBe("42501");

    const ins = await client.from("channel_destinations").insert({
      owner_id: owner.id,
      channel: "telegram",
      value: "987654321",
    });
    expect(ins.error?.code).toBe("42501");

    const upd = await client
      .from("channel_destinations")
      .update({ value: "000000" })
      .eq("id", SEED_PANEL.ownerDestinationId);
    expect(upd.error?.code).toBe("42501");

    const del = await client
      .from("channel_destinations")
      .delete()
      .eq("id", SEED_PANEL.ownerDestinationId);
    expect(del.error?.code).toBe("42501");
  });

  test("authenticated cannot update is_operator, orcid or sign_in_method on users", async () => {
    const owner = seedUserOf("owner");
    const { client } = await signInAs(owner);

    const promote = await client
      .from("users")
      .update({ is_operator: true })
      .eq("id", owner.id);
    expect(promote.error?.code).toBe("42501");

    const writeOrcid = await client
      .from("users")
      .update({ orcid: "0000-0001-9000-001X" })
      .eq("id", owner.id);
    expect(writeOrcid.error?.code).toBe("42501");

    const writeMethod = await client
      .from("users")
      .update({ sign_in_method: "orcid" })
      .eq("id", owner.id);
    expect(writeMethod.error?.code).toBe("42501");

    const insertUser = await client.from("users").insert({
      id: owner.id,
      sign_in_method: "orcid",
      is_operator: true,
    });
    expect(insertUser.error?.code).toBe("42501");

    const deleteUser = await client.from("users").delete().eq("id", owner.id);
    expect(deleteUser.error?.code).toBe("42501");

    const verify = await adminClient()
      .from("users")
      .select("is_operator, orcid, sign_in_method")
      .eq("id", owner.id)
      .single();
    expect(verify.error).toBeNull();
    expect(verify.data).toEqual({
      is_operator: false,
      orcid: SEED_OWNER_ORCID,
      sign_in_method: "email",
    });
  });

  test("authenticated targets insert and update are restricted to the granted columns", async () => {
    const owner = seedUserOf("owner");
    const { client } = await signInAs(owner);

    const forbiddenInserts: Record<string, unknown>[] = [
      {
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/col-space-${randomUUID()}`,
        journal_space_id: SEED_PANEL.journalSpaceId,
      },
      {
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/col-sub-${randomUUID()}`,
        submission_id: "SUB-FORBIDDEN",
      },
      {
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/col-dest-${randomUUID()}`,
        destination_id: SEED_PANEL.ownerDestinationId,
      },
      {
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/col-chan-${randomUUID()}`,
        channel: "slack",
      },
      {
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/col-active-${randomUUID()}`,
        active: false,
      },
    ];
    for (const row of forbiddenInserts) {
      const result = await client.from("targets").insert(row);
      expect(result.error?.code).toBe("42501");
    }

    const forbiddenUpdates: Record<string, unknown>[] = [
      { active: false },
      { channel: "discord" },
      { destination_id: SEED_PANEL.editorDestinationId },
      { destination_last4: "9999" },
      { journal_space_id: SEED_PANEL.journalSpaceId },
      { identifier: "10.0000/tampered" },
    ];
    for (const patch of forbiddenUpdates) {
      const result = await client
        .from("targets")
        .update(patch)
        .eq("id", SEED_PANEL.ownerPaperTargetId);
      expect(result.error?.code).toBe("42501");
    }
  });

  test("trigger functions are not executable by anon or authenticated", async () => {
    const anon = anonClient();
    const { client } = await signInAs(seedUserOf("owner"));

    for (const fn of TRIGGER_FUNCTIONS) {
      const asAnon = await anon.rpc(fn);
      expect(asAnon.error, `anon rpc(${fn})`).not.toBeNull();

      const asAuth = await client.rpc(fn);
      expect(asAuth.error, `authenticated rpc(${fn})`).not.toBeNull();
    }
  });
});
