-- repair-loop: model call accounting (owner: repair-loop spec).
-- Schema `engine` and the necro_* roles come from worker-foundation's first migration.
-- No foreign keys: run_id is a plain uuid so this file applies in any order relative to other specs.

create table engine.model_calls (
    id uuid primary key default gen_random_uuid(),
    run_id uuid,
    job_id text not null,
    purpose text not null check (purpose in (
        'repair', 'cell_labeling', 'claim_extraction', 'claim_mapping',
        'figure_comparison', 'qualitative_assessment', 'error_summary', 'report_text'
    )),
    tier text not null check (tier in ('large', 'small')),
    model_id text not null,
    key_project text not null check (key_project in ('public', 'private')),
    input_tokens int not null check (input_tokens >= 0),
    output_tokens int not null check (output_tokens >= 0),
    cost numeric(12, 6),
    prompt_text text,
    response_text text,
    created_at timestamptz not null default now(),
    check (
        purpose in ('repair', 'cell_labeling')
        or (prompt_text is null and response_text is null)
    )
);

create index model_calls_run_id_idx on engine.model_calls (run_id);

create table engine.token_counters (
    day date not null,
    tier text not null check (tier in ('large', 'small')),
    key_project text not null check (key_project in ('public', 'private')),
    used bigint not null default 0 check (used >= 0),
    reserved bigint not null default 0 check (reserved >= 0),
    primary key (day, tier, key_project)
);

revoke all on engine.model_calls, engine.token_counters
    from public, anon, authenticated, service_role;

-- Repairer: reads every row, inserts rows, may clear the text columns; owns the counters.
grant select, insert on engine.model_calls to necro_repairer;
grant update (prompt_text, response_text) on engine.model_calls to necro_repairer;
grant select, insert, update, delete on engine.token_counters to necro_repairer;

-- Verifier and reporter: metadata only. Neither can write nor read the text columns.
grant insert (id, run_id, job_id, purpose, tier, model_id, key_project,
              input_tokens, output_tokens, cost, created_at)
    on engine.model_calls to necro_verifier, necro_reporter;
grant select (id, run_id, job_id, purpose, tier, model_id, key_project,
              input_tokens, output_tokens, cost, created_at)
    on engine.model_calls to necro_verifier, necro_reporter, necro_scheduler;
grant select, insert, update on engine.token_counters to necro_verifier, necro_reporter;
