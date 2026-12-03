-- code-pulse tables (owner: code-pulse spec).
-- Schema `engine` and the necro_* roles come from worker-foundation's first migration.
-- No foreign key points at a table another spec owns (runs, papers, artifacts).

create table engine.code_runs (
    run_id uuid primary key,
    achieved_level int check (achieved_level between 0 and 3),
    revision_sha text,
    revision_date timestamptz,
    revision_source text check (
        revision_source in ('publication_date', 'earliest_commit', 'current')
    ),
    revision_reason text,
    code_address text,
    code_address_source text,
    level0_label text,
    scan jsonb,
    notebooks text[],
    skipped_notebooks text[],
    environment_id uuid,
    lock_hash text,
    levels_completed int[],
    level2_reason text,
    sample_applied jsonb,
    current_version_execution_id uuid,
    current_version_note text,
    deletion_state text not null default 'none' check (deletion_state in ('none', 'pending', 'done')),
    deleted_at timestamptz,
    deleted_objects int
);

create table engine.cells (
    cell_id text not null,
    run_id uuid not null,
    snapshot_id text,
    notebook_path text not null,
    cell_index int not null,
    source text not null,
    primary key (run_id, cell_id)
);

create table engine.environments (
    id uuid primary key default gen_random_uuid(),
    lock_hash text not null unique,
    status text not null check (status in ('building', 'ready', 'failed')),
    python_chosen text,
    python_used text,
    python_declared text,
    platform text,
    install_path text check (install_path in ('pinned_to_publication_date', 'unpinned', 'repaired')),
    cutoff date,
    packages jsonb,
    engine_packages jsonb,
    lock_key text,
    failure_reason text,
    log_key text,
    confidential boolean not null default false,
    built_by_run uuid,
    created_at timestamptz not null default now()
);

create table engine.executions (
    id uuid primary key default gen_random_uuid(),
    run_id uuid not null,
    role text not null check (role in ('primary', 'current_version')),
    level int,
    kind text not null check (kind in ('level', 'trial', 'run_until')),
    revision_sha text,
    failing_cell text,
    error_class text,
    stopped_by text,
    resumed_from_checkpoint boolean not null default false,
    started_at timestamptz,
    ended_at timestamptz
);

create table engine.cell_runs (
    execution_id uuid not null,
    cell_id text not null,
    status text not null,
    duration_s double precision,
    error_type text,
    error_message text,
    traceback text,
    output_key text,
    output_truncated boolean not null default false,
    original_size bigint,
    primary key (execution_id, cell_id)
);

create table engine.downloads (
    run_id uuid not null,
    artifact_id uuid not null,
    url text not null,
    size bigint,
    sha256 text,
    file_key text,
    primary key (run_id, artifact_id)
);

grant select, insert, update, delete on
    engine.code_runs, engine.cells, engine.environments,
    engine.executions, engine.cell_runs, engine.downloads
    to necro_code_pulse;

grant select on engine.cells to necro_verifier, necro_repairer, necro_reporter;
grant select on engine.environments, engine.code_runs
    to necro_scheduler, necro_reporter, necro_repairer;
grant select on engine.cell_runs, engine.executions to necro_repairer, necro_reporter;
grant select on engine.code_runs, engine.executions, engine.cell_runs to necro_verifier;
grant select on engine.downloads to necro_link_pulse;
