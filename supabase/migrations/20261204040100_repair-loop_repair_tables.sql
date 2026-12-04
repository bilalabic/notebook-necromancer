-- repair-loop: recipes, recipe uses, cell labels, repair runs and attempts, recipe learning
-- (owner: repair-loop spec).
-- Schema `engine` and the necro_* roles come from worker-foundation's first migration.
-- No foreign keys: ids from other specs (run_id, paper_id, execution_id) are plain uuids so this
-- file applies in any order relative to the other specs' migrations.

create table engine.recipes (
    id text primary key,
    sig_exception text not null,
    sig_message text not null,
    sig_package text not null,
    versions text,
    fix_kind text not null,
    description text not null,
    before text,
    after text,
    verified_count int not null default 0 check (verified_count >= 0),
    status text not null check (status in ('candidate', 'proposed', 'library')),
    origin text not null check (origin in ('shipped', 'learned')),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    -- A learned recipe can never reach the library; only shipped files carry that status (R13.4).
    check (origin = 'shipped' or status <> 'library')
);

create table engine.recipe_uses (
    recipe_id text not null,
    run_id uuid not null,
    paper_id uuid not null,
    result text not null check (result in ('works_in_sandbox', 'failed_in_sandbox')),
    counted boolean not null default false,
    primary key (recipe_id, run_id)
);

create table engine.cell_labels (
    run_id uuid not null,
    cell_id text not null,
    source_hash text not null,
    label text not null check (label in ('plumbing', 'scientific')),
    model_id text not null,
    labeled_at timestamptz not null default now(),
    primary key (run_id, cell_id)
);

create table engine.repair_runs (
    run_id uuid primary key,
    started_at timestamptz not null default now(),
    ended_at timestamptz,
    rounds_used int not null default 0 check (rounds_used >= 0),
    outcome text,
    reason_code text,
    limit_hit text,
    -- The rest of the stage result: why a failed run failed, when a deferred run may start
    -- again, and the attempts that fixed a repaired run (RepairOutcome).
    error_class text check (error_class in (
        'network_external', 'environment', 'code', 'infrastructure'
    )),
    not_before timestamptz,
    fix_attempt_ids uuid[] not null default '{}'::uuid[],
    deletion_state text not null default 'none' check (deletion_state in ('none', 'pending', 'done')),
    deleted_at timestamptz,
    -- Only a failed run carries an error class and only a deferred run carries not_before.
    check (error_class is null or outcome is not distinct from 'failed'),
    check (not_before is null or outcome is not distinct from 'deferred')
);

create table engine.repair_attempts (
    id uuid primary key default gen_random_uuid(),
    run_id uuid not null,
    round int not null check (round >= 0),
    sig_exception text not null,
    sig_message text not null,
    sig_package text not null,
    package_version text,
    source text not null check (source in ('recipe', 'rule', 'model')),
    recipe_id text,
    fix_kind text not null,
    diff text not null,
    changed_lines int not null check (changed_lines >= 0),
    bundle_key text not null,
    fix_status text check (fix_status in (
        'works_in_sandbox', 'failed_in_sandbox',
        'rejected_scientific_cell', 'rejected_target_constant'
    )),
    reject_reason text,
    execution_id uuid,
    refused_tool_calls jsonb not null default '[]'::jsonb,
    tokens int not null default 0 check (tokens >= 0),
    explanation text not null default '',
    created_at timestamptz not null default now(),
    -- "works in sandbox" needs the sandbox execution that proves it (R9.3).
    check (fix_status is distinct from 'works_in_sandbox' or execution_id is not null)
);

create index repair_attempts_run_id_idx on engine.repair_attempts (run_id);
create index recipe_uses_recipe_id_idx on engine.recipe_uses (recipe_id);

create table engine.recipe_learning_runs (
    run_id uuid primary key,
    state text not null check (state in ('pending', 'done', 'failed')),
    finished_at timestamptz
);

-- The origin of a recipe never changes, for every role including the table owner (R13.12).
create function engine.recipes_origin_immutable() returns trigger
    language plpgsql
    set search_path = ''
as $$
begin
    if new.origin is distinct from old.origin then
        raise exception 'recipes.origin is immutable';
    end if;
    return new;
end;
$$;

create trigger recipes_origin_immutable
    before update on engine.recipes
    for each row execute function engine.recipes_origin_immutable();

-- The verifier may only turn a works_in_sandbox attempt into rejected_target_constant, with the
-- fixed reason string, so the repairer learns no file, line or claim from it (R15.8).
-- Not security definer: current_user is the role that runs the UPDATE.
create function engine.repair_attempts_verifier_guard() returns trigger
    language plpgsql
    set search_path = ''
as $$
begin
    if current_user = 'necro_verifier' then
        if old.fix_status is distinct from 'works_in_sandbox'
           or new.fix_status is distinct from 'rejected_target_constant'
           or new.reject_reason is distinct from 'rejected_target_constant' then
            raise exception 'verifier may only reject a works_in_sandbox attempt as rejected_target_constant';
        end if;
    end if;
    return new;
end;
$$;

create trigger repair_attempts_verifier_guard
    before update on engine.repair_attempts
    for each row execute function engine.repair_attempts_verifier_guard();

-- A run that ended as data_missing stays data_missing, for every role including the table owner:
-- lost data is never reported as repaired later (necro-rules 6). Other outcomes stay changeable,
-- so failed and deferred runs can be resumed and finished.
create function engine.repair_runs_data_missing_final() returns trigger
    language plpgsql
    set search_path = ''
as $$
begin
    if old.outcome = 'data_missing' and new.outcome is distinct from 'data_missing' then
        raise exception 'repair_runs.outcome data_missing is final';
    end if;
    return new;
end;
$$;

create trigger repair_runs_data_missing_final
    before update on engine.repair_runs
    for each row execute function engine.repair_runs_data_missing_final();

revoke execute on function engine.recipes_origin_immutable(), engine.repair_attempts_verifier_guard(),
    engine.repair_runs_data_missing_final()
    from public, anon, authenticated;

revoke all on engine.recipes, engine.recipe_uses, engine.cell_labels, engine.repair_runs,
    engine.repair_attempts, engine.recipe_learning_runs
    from public, anon, authenticated, service_role;

-- Repairer: select, insert, delete on every table; update on every column except recipes.id and
-- recipes.origin.
grant select, insert, delete on engine.recipes, engine.recipe_uses, engine.cell_labels,
    engine.repair_runs, engine.repair_attempts, engine.recipe_learning_runs to necro_repairer;
grant update on engine.recipe_uses, engine.cell_labels, engine.repair_runs,
    engine.repair_attempts, engine.recipe_learning_runs to necro_repairer;
grant update (sig_exception, sig_message, sig_package, versions, fix_kind, description,
              before, after, verified_count, status, created_at, updated_at)
    on engine.recipes to necro_repairer;

-- Verifier: reads attempt diffs for the cheat check; may change only fix_status and reject_reason.
grant select on engine.repair_attempts to necro_verifier;
grant update (fix_status, reject_reason) on engine.repair_attempts to necro_verifier;

-- Reporter: reads every repair table.
grant select on engine.recipes, engine.recipe_uses, engine.cell_labels, engine.repair_runs,
    engine.repair_attempts, engine.recipe_learning_runs to necro_reporter;

-- Scheduler: run and learning state only.
grant select on engine.repair_runs, engine.recipe_learning_runs to necro_scheduler;
