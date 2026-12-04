-- link-pulse link checks (owner: link-pulse spec).
-- Schema `engine` and the necro_* roles come from worker-foundation's first migration.
-- No foreign key points at a table another spec owns (runs, papers, artifacts).
-- The table has no row level security: like the other engine tables it is reachable only through
-- the grants below, and the default privileges of schema engine give anon and authenticated nothing.

create table engine.link_checks (
    id uuid primary key default gen_random_uuid(),
    run_id uuid not null,
    artifact_id uuid not null,
    paper_id uuid not null,
    url text not null,
    normalized_url text not null,
    kind text not null,
    source text not null,
    state text not null check (state in ('alive', 'dead', 'recovered', 'could_not_check')),
    reason text not null,
    hops jsonb not null,
    final_url text,
    checked_at timestamptz not null,
    duration_ms int,
    per_source jsonb,
    overall_recovery text check (
        overall_recovery in ('found', 'not_found', 'could_not_check', 'no_archive_source')
    ),
    unavailable_sources text[] not null default '{}',
    lost boolean not null default false,
    new_address text,
    recovery_source text,
    recovery_ref text,
    evidence jsonb,
    rejected_candidates jsonb,
    reference_state text,
    transition text check (
        transition in ('died', 'came_back', 'not_checked', 'first_check', 'unchanged')
    ),
    constraint link_checks_run_artifact_key unique (run_id, artifact_id),
    constraint link_checks_lost_implies_dead check (not lost or state = 'dead')
);

create index link_checks_artifact_checked_idx on engine.link_checks (artifact_id, checked_at desc);
create index link_checks_run_url_idx on engine.link_checks (run_id, normalized_url);

-- A lost result is final: once a row is lost it never changes (R10.6).
create function engine.link_checks_lost_immutable() returns trigger
language plpgsql
as $$
begin
    if old.lost then
        raise exception 'link_checks row % is lost and cannot be updated', old.id
            using errcode = 'restrict_violation';
    end if;
    return new;
end;
$$;

revoke execute on function engine.link_checks_lost_immutable() from public, anon, authenticated;

create trigger link_checks_lost_immutable
    before update on engine.link_checks
    for each row execute function engine.link_checks_lost_immutable();

revoke all on engine.link_checks from public, anon, authenticated, service_role;
grant select, insert, update, delete on engine.link_checks to necro_link_pulse;
grant select on engine.link_checks
    to necro_code_pulse, necro_scheduler, necro_reporter, necro_repairer;
