-- reports: reports, findings, badges, resurrection_specs, notifications, check_failures
-- (owner: reports spec).
-- Schema `engine` and the necro_* roles come from worker-foundation's first migration.
-- No foreign key points at tables owned by other specs (papers, runs, targets, journal_spaces):
-- their ids are plain uuids so confidential cleanup and deletions stay decoupled.

-- ---------------------------------------------------------------------------------------------
-- tables
-- ---------------------------------------------------------------------------------------------

create table public.reports (
    id uuid primary key default gen_random_uuid(),
    run_id uuid unique not null,
    paper_id uuid not null,
    run_type text not null check (run_type in ('link_pulse', 'code_pulse', 'full_replication')),
    schema_version int not null,
    report jsonb not null,
    overall_status text check (
        overall_status in ('working', 'repairable', 'unrepairable', 'data_missing')
    ),
    reason_code text,
    public_label text,
    achieved_level int,
    confidential boolean not null,
    checked_at timestamptz not null,
    created_at timestamptz not null default now(),
    pdf_state text not null default 'pending' check (pdf_state in ('pending', 'done', 'failed')),
    pdf_attempts int not null default 0 check (pdf_attempts >= 0),
    pdf_key text,
    -- Confidential code-pulse and full-replication reports never carry a public label (R17.2).
    constraint reports_public_label_matches_confidential
        check (run_type = 'link_pulse' or confidential = (public_label is null))
);

create index reports_paper_checked_idx
    on public.reports (paper_id, checked_at desc);
create index reports_paper_type_checked_idx
    on public.reports (paper_id, run_type, checked_at desc);

alter table public.reports enable row level security;

create table public.findings (
    id uuid primary key default gen_random_uuid(),
    run_id uuid not null,
    stage text not null check (stage in ('link_check', 'repairing', 'verifying', 'reported')),
    what_broke text not null check (length(what_broke) > 0),
    why text not null,
    evidence jsonb check (
        evidence is null
        or (
            jsonb_typeof(evidence) = 'object'
            and evidence ? 'excerpt'
            and evidence ? 'log_location'
        )
    ),
    before_snippet text,
    after_snippet text,
    fix_status text check (
        fix_status in (
            'works_in_sandbox',
            'failed_in_sandbox',
            'rejected_scientific_cell',
            'rejected_target_constant'
        )
    ),
    class text not null check (class in ('plumbing', 'scientific')),
    priority text not null check (priority in ('high', 'medium', 'low')),
    cell_id text,
    notebook_path text,
    url text,
    claim_id uuid,
    file text,
    line int,
    finding_key text not null,
    created_at timestamptz not null default now(),
    -- Scientific cards never carry an after snippet (R5.2).
    constraint findings_scientific_no_after_snippet
        check (class <> 'scientific' or after_snippet is null),
    -- The reporter writes no fix cards.
    constraint findings_reported_no_fix_status
        check (stage <> 'reported' or fix_status is null)
);

create index findings_run_id_idx on public.findings (run_id);

alter table public.findings enable row level security;

create table public.badges (
    paper_id uuid primary key,
    report_id uuid not null references public.reports (id),
    badge_text text not null,
    level_label text,
    checked_at timestamptz not null,
    issuer text not null,
    criteria_path text not null,
    updated_at timestamptz not null default now()
);

alter table public.badges enable row level security;

create table public.resurrection_specs (
    run_id uuid primary key,
    requirements_key text not null,
    design_key text not null,
    tasks_key text not null,
    created_at timestamptz not null default now()
);

alter table public.resurrection_specs enable row level security;

create table engine.notifications (
    id uuid primary key default gen_random_uuid(),
    kind text not null check (kind in ('change', 'check_failed')),
    target_id uuid,
    journal_space_id uuid,
    run_id uuid,
    report_ids uuid[] not null default '{}',
    covers_until timestamptz,
    channel text not null check (channel in ('slack', 'telegram', 'discord')),
    destination_id uuid not null,
    body text not null,
    idempotency_key text unique not null,
    status text not null default 'pending' check (
        status in ('pending', 'delivering', 'delivered', 'failed')
    ),
    claimed_by_job uuid,
    claim_expires_at timestamptz,
    attempts int not null default 0 check (attempts >= 0),
    next_attempt_at timestamptz not null default now(),
    last_error text,
    delivered_at timestamptz,
    created_at timestamptz not null default now(),
    constraint notifications_owner_required
        check (target_id is not null or journal_space_id is not null)
);

create index notifications_target_change_idx
    on engine.notifications (target_id, covers_until desc)
    where kind = 'change' and target_id is not null;
create index notifications_status_next_attempt_idx
    on engine.notifications (status, next_attempt_at)
    where status in ('pending', 'delivering');

create table engine.check_failures (
    run_id uuid primary key,
    paper_id uuid not null,
    failed_at timestamptz not null,
    failed_stage text,
    failed_service text,
    confidential boolean not null,
    notification_id uuid,
    recorded_at timestamptz not null default now()
);

create index check_failures_paper_id_idx
    on engine.check_failures (paper_id, failed_at desc);

-- ---------------------------------------------------------------------------------------------
-- immutability triggers (R1.4, R18.5)
-- ---------------------------------------------------------------------------------------------

create function engine.reports_immutable() returns trigger
    language plpgsql
    security invoker
    set search_path = ''
as $$
begin
    if new.id is distinct from old.id
        or new.run_id is distinct from old.run_id
        or new.paper_id is distinct from old.paper_id
        or new.run_type is distinct from old.run_type
        or new.schema_version is distinct from old.schema_version
        or new.report is distinct from old.report
        or new.overall_status is distinct from old.overall_status
        or new.reason_code is distinct from old.reason_code
        or new.public_label is distinct from old.public_label
        or new.achieved_level is distinct from old.achieved_level
        or new.confidential is distinct from old.confidential
        or new.checked_at is distinct from old.checked_at
        or new.created_at is distinct from old.created_at
    then
        raise exception 'stored report fields are immutable; only pdf_* columns may change';
    end if;
    return new;
end;
$$;

create trigger reports_immutable
    before update on public.reports
    for each row execute function engine.reports_immutable();

create function engine.resurrection_specs_immutable() returns trigger
    language plpgsql
    security invoker
    set search_path = ''
as $$
begin
    raise exception 'resurrection_specs rows are immutable once written';
end;
$$;

create trigger resurrection_specs_immutable
    before update on public.resurrection_specs
    for each row execute function engine.resurrection_specs_immutable();

-- ---------------------------------------------------------------------------------------------
-- row level security policies for engine roles
-- ---------------------------------------------------------------------------------------------

-- public.reports
create policy engine_necro_reporter_all
    on public.reports for all to necro_reporter using (true) with check (true);
create policy engine_necro_scheduler_select
    on public.reports for select to necro_scheduler using (true);

-- public.findings
create policy engine_necro_link_pulse_insert
    on public.findings for insert to necro_link_pulse with check (true);
create policy engine_necro_repairer_insert
    on public.findings for insert to necro_repairer with check (true);
create policy engine_necro_verifier_insert
    on public.findings for insert to necro_verifier with check (true);
create policy engine_necro_reporter_insert
    on public.findings for insert to necro_reporter with check (true);
create policy engine_necro_reporter_select
    on public.findings for select to necro_reporter using (true);
create policy engine_necro_reporter_delete
    on public.findings for delete to necro_reporter using (true);

-- public.badges
create policy engine_necro_reporter_all
    on public.badges for all to necro_reporter using (true) with check (true);

-- public.resurrection_specs
create policy engine_necro_reporter_all
    on public.resurrection_specs for all to necro_reporter using (true) with check (true);

-- ---------------------------------------------------------------------------------------------
-- grants and revokes (R15.8, R18.3, R20)
-- ---------------------------------------------------------------------------------------------

revoke execute on function engine.reports_immutable()
    from public, anon, authenticated, service_role;
revoke execute on function engine.resurrection_specs_immutable()
    from public, anon, authenticated, service_role;

revoke all on public.reports, public.findings, public.badges, public.resurrection_specs
    from public, anon, authenticated,
        necro_resolver, necro_link_pulse, necro_code_pulse,
        necro_repairer, necro_verifier, necro_reporter, necro_scheduler;

revoke all on engine.notifications, engine.check_failures
    from public, anon, authenticated, service_role,
        necro_resolver, necro_link_pulse, necro_code_pulse,
        necro_repairer, necro_verifier, necro_reporter, necro_scheduler;

-- Web roles: anon denied; authenticated select-only (rows filtered by web-panel's RLS policies).
grant select on public.reports, public.findings, public.badges, public.resurrection_specs
    to authenticated;

-- Reporter: owns reports, resurrection_specs, badges, findings, notifications, check_failures.
grant select, insert on public.reports to necro_reporter;
grant update (pdf_state, pdf_attempts, pdf_key) on public.reports to necro_reporter;
grant select, insert on public.resurrection_specs to necro_reporter;
grant select, insert, update on public.badges to necro_reporter;
grant select, insert, delete on public.findings to necro_reporter;
grant select, insert, update on engine.notifications, engine.check_failures to necro_reporter;

-- Stage roles: insert-only on findings, never select (necro-rules 2).
grant insert on public.findings to necro_link_pulse, necro_repairer, necro_verifier;

-- Scheduler: select only (id, run_id, pdf_state) on reports; nothing on notifications or
-- check_failures (R15.8).
grant select (id, run_id, pdf_state) on public.reports to necro_scheduler;
