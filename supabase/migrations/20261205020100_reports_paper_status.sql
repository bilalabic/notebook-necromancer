-- reports: public.paper_status view (owner: reports spec, R13, R20.4, R21).
-- Reads only public relations (public.papers, public.reports, public.runs) with
-- security_invoker = true so web-panel's RLS policies on those tables control row visibility
-- without exposing schema engine to authenticated users.

create view public.paper_status
    with (security_invoker = true)
as
select
    p.id as paper_id,
    case cp.overall_status
        when 'working' then 'working'
        when 'repairable' then 'repaired'
        when 'unrepairable' then 'unrepairable'
        when 'data_missing' then 'data_missing'
        else 'not_checked'
    end as paper_state,
    cp.reason_code,
    case
        when cp.id is null then 'Not checked yet'
        when cp.confidential then null
        when cp.overall_status = 'working' then 'Reproducible'
        when cp.overall_status = 'repairable' then 'Reproducible with a tested fix'
        when cp.overall_status = 'data_missing' then 'Code or data unavailable'
        when cp.overall_status = 'unrepairable' then 'Not automatically repairable'
        else 'Not checked yet'
    end as public_label,
    cp.achieved_level,
    cp.checked_at,
    latest.id as latest_report_id,
    case
        when cf.failed_at is not null
            and (latest.checked_at is null or cf.failed_at > latest.checked_at)
            then cf.failed_at
        else null
    end as last_check_failed_at
from public.papers p
left join lateral (
    select
        r.id,
        r.overall_status,
        r.reason_code,
        r.achieved_level,
        r.confidential,
        r.checked_at
    from public.reports r
    where r.paper_id = p.id
      and r.run_type in ('code_pulse', 'full_replication')
    order by r.checked_at desc, r.created_at desc, r.id desc
    limit 1
) cp on true
left join lateral (
    select
        r.id,
        r.checked_at
    from public.reports r
    where r.paper_id = p.id
    order by r.checked_at desc, r.created_at desc, r.id desc
    limit 1
) latest on true
left join lateral (
    select max(u.failed_at) as failed_at
    from public.runs u
    where u.paper_id = p.id
      and u.closed_reason = 'check_failed'
      and u.failed_at is not null
) cf on true;

revoke all on public.paper_status
    from public, anon, authenticated,
        necro_resolver, necro_link_pulse, necro_code_pulse,
        necro_repairer, necro_verifier, necro_reporter, necro_scheduler;
grant select on public.paper_status to authenticated;
