-- verifier: claims, extractions, claim mappings, claim results, critical cells (owner: verifier spec).
-- Schemas `engine` and `verifier_private` and the necro_* roles come from worker-foundation's first
-- migration. No foreign key points at a table another spec owns (papers, runs): ids from other
-- specs are plain uuids so confidential cleanup and the resolver's deletes stay independent.
-- `verifier_private` is never exposed through the Supabase API (it is absent from config.toml).

-- ---------------------------------------------------------------------------------------------
-- tables
-- ---------------------------------------------------------------------------------------------

create table verifier_private.claims (
    id uuid primary key default gen_random_uuid(),
    paper_id uuid not null,
    text_hash text not null,
    kind text not null check (kind in ('numeric', 'figure', 'qualitative')),
    claim text not null,
    value numeric,
    value_text text,
    unit text,
    table_figure text,
    source_location text,
    rel_tol numeric,
    abs_tol numeric,
    partial_rel_tol numeric,
    partial_abs_tol numeric,
    partial_factor numeric,
    created_at timestamptz not null default now(),
    -- A numeric claim carries the number and the text it was read from.
    check (kind <> 'numeric' or (value is not null and value_text is not null))
);

create index claims_paper_id_idx on verifier_private.claims (paper_id);
create index claims_text_hash_idx on verifier_private.claims (text_hash);

create table verifier_private.extractions (
    text_hash text primary key,
    paper_id uuid not null,
    status text not null check (
        status in ('extracted', 'no_claims_extracted', 'paper_text_unavailable')
    ),
    -- Rejected claims: claim text, value text and the reason.
    rejected jsonb not null default '[]'::jsonb,
    model_tokens int,
    created_at timestamptz not null default now()
);

create index extractions_paper_id_idx on verifier_private.extractions (paper_id);

create table verifier_private.claim_mappings (
    run_id uuid not null,
    claim_id uuid not null references verifier_private.claims (id) on delete cascade,
    cell_id text,
    snapshot_id text,
    method text check (method in ('deterministic', 'llm')),
    locator jsonb,
    read_at timestamptz,
    primary key (run_id, claim_id)
);

create table verifier_private.claim_results (
    run_id uuid not null,
    claim_id uuid not null,
    claim text not null,
    table_figure text,
    kind text not null check (kind in ('numeric', 'figure', 'qualitative')),
    unit text,
    verdict text not null check (
        verdict in ('replicated', 'partial', 'not_replicated', 'not_checked', 'data_missing')
    ),
    reason text not null,
    confidence text not null check (confidence in ('measured', 'low')),
    level_label text,
    final_call text not null check (final_call in ('measurement', 'human')),
    model_label text,
    achieved_level int,
    run_data_missing boolean not null,
    paper_value numeric,
    produced_value numeric,
    tolerance numeric,
    partial_factor numeric,
    abs_diff numeric,
    rel_diff numeric,
    created_at timestamptz not null default now(),
    primary key (run_id, claim_id),
    -- A run that lost data never carries a comparison verdict, and a data_missing verdict only
    -- exists on such a run (necro-rules 6).
    constraint claim_results_data_missing_never_replicated
        check (not (run_data_missing and verdict in ('replicated', 'partial'))),
    constraint claim_results_data_missing_verdict_needs_flag
        check (verdict <> 'data_missing' or run_data_missing)
);

-- The critical-cells record of a run: cell identifiers only, written once (the primary key).
create table engine.critical_cells (
    run_id uuid primary key,
    cell_ids text[] not null default '{}',
    reason text check (reason is null or reason = 'no_mapped_claims'),
    created_at timestamptz not null default now(),
    check (cardinality(cell_ids) > 0 or reason is not null)
);

-- ---------------------------------------------------------------------------------------------
-- locator immutability (R4.5)
-- ---------------------------------------------------------------------------------------------

-- Once the verifier has read a produced value through a mapping, the cell and the locator of that
-- mapping stay as they were, for every role including the table owner: the place a value is read
-- from is never chosen after the output was seen. read_at itself cannot be cleared either, or the
-- guard could be switched off. Not security definer: it only compares the old and new row.
create function verifier_private.claim_mappings_locator_immutable() returns trigger
    language plpgsql
    set search_path = ''
as $$
begin
    if old.read_at is not null then
        if new.locator is distinct from old.locator or new.cell_id is distinct from old.cell_id then
            raise exception 'claim_mappings.locator and cell_id are immutable once read_at is set';
        end if;
        if new.read_at is null then
            raise exception 'claim_mappings.read_at cannot be cleared';
        end if;
    end if;
    return new;
end;
$$;

create trigger claim_mappings_locator_immutable
    before update on verifier_private.claim_mappings
    for each row execute function verifier_private.claim_mappings_locator_immutable();

-- ---------------------------------------------------------------------------------------------
-- confidential cleanup (R15.3, R15.5)
-- ---------------------------------------------------------------------------------------------

-- The only delete path on the verifier tables: no role holds a delete grant, so a data_missing row
-- cannot be deleted and inserted again with another verdict (R11.3). It refuses unless public.runs
-- holds that run with that paper and confidential = true. It runs as the migration owner with an
-- empty search_path, and every table name is qualified.
create function verifier_private.delete_confidential(p_run uuid, p_paper uuid) returns jsonb
    language plpgsql
    security definer
    set search_path = ''
as $$
declare
    v_mappings int;
    v_results int;
    v_critical int;
    v_claims int;
    v_extractions int;
begin
    if p_run is null or p_paper is null or not exists (
        select 1 from public.runs r
        where r.id = p_run and r.paper_id = p_paper and r.confidential = true
    ) then
        raise exception 'not_confidential';
    end if;

    delete from verifier_private.claim_mappings m where m.run_id = p_run;
    get diagnostics v_mappings = row_count;

    delete from verifier_private.claim_results cr where cr.run_id = p_run;
    get diagnostics v_results = row_count;

    delete from engine.critical_cells cc where cc.run_id = p_run;
    get diagnostics v_critical = row_count;

    -- Mappings of other runs that point at the paper's claims go with the claims (on delete cascade).
    delete from verifier_private.claims c where c.paper_id = p_paper;
    get diagnostics v_claims = row_count;

    delete from verifier_private.extractions e where e.paper_id = p_paper;
    get diagnostics v_extractions = row_count;

    return pg_catalog.jsonb_build_object(
        'claims', v_claims,
        'extractions', v_extractions,
        'claim_results', v_results,
        'claim_mappings', v_mappings,
        'critical_cells', v_critical
    );
end;
$$;

-- ---------------------------------------------------------------------------------------------
-- grants (R13, R17)
-- ---------------------------------------------------------------------------------------------

revoke execute on function verifier_private.claim_mappings_locator_immutable()
    from public, anon, authenticated, service_role;

revoke execute on function verifier_private.delete_confidential(uuid, uuid)
    from public, anon, authenticated, service_role, necro_repairer, necro_link_pulse,
        necro_resolver, necro_reporter, necro_code_pulse, necro_scheduler;
grant execute on function verifier_private.delete_confidential(uuid, uuid) to necro_verifier;

revoke all on schema verifier_private
    from public, anon, authenticated, service_role, necro_repairer, necro_link_pulse,
        necro_resolver, necro_code_pulse, necro_scheduler;
grant usage on schema verifier_private to necro_verifier, necro_reporter;

revoke all on verifier_private.claims, verifier_private.extractions,
    verifier_private.claim_mappings, verifier_private.claim_results, engine.critical_cells
    from public, anon, authenticated, service_role, necro_repairer, necro_link_pulse,
        necro_resolver;
revoke all on verifier_private.claims, verifier_private.extractions,
    verifier_private.claim_mappings, verifier_private.claim_results
    from necro_code_pulse, necro_scheduler;
revoke all on verifier_private.claims, verifier_private.extractions,
    verifier_private.claim_mappings, engine.critical_cells
    from necro_reporter;

-- Verifier: insert and read; no update on claims and claim_results (tolerances and verdicts are
-- immutable) and no delete on any table.
grant select, insert on verifier_private.claims, verifier_private.extractions,
    verifier_private.claim_results to necro_verifier;
grant select, insert, update on verifier_private.claim_mappings to necro_verifier;
grant select, insert on engine.critical_cells to necro_verifier;

-- Reporter: the results only.
grant select on verifier_private.claim_results to necro_reporter;

-- Code-pulse reads the critical cells to choose what level 2 runs; the scheduler reads them to
-- reschedule a deferred run job.
grant select on engine.critical_cells to necro_code_pulse, necro_scheduler;
