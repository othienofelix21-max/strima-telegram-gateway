-- Owner controls for the worker. Apply after worker_rpc.sql.
create or replace function public.strima_studio_transfer_control(
  p_action text default 'overview', p_payload jsonb default '{}'::jsonb
) returns jsonb language plpgsql security definer set search_path = '' as $f$
declare
  cfg strima_admin.movie_transfer_settings%rowtype;
  job_counts jsonb;
  live_workers integer;
  pending integer;
  assigned integer;
  run_id uuid;
begin
  if auth.uid() is null or not exists (
    select 1 from public.profiles where id=auth.uid() and role='super_admin' and not is_blocked
  ) then raise exception 'Owner access required' using errcode='42501'; end if;

  perform pg_advisory_xact_lock(hashtext('strima-movie-transfer-concurrency'));
  select * into cfg from strima_admin.movie_transfer_settings where singleton for update;
  if p_action='configure' then
    if cfg.desired_state='running' then raise exception 'Pause transfers before changing settings'; end if;
    update strima_admin.movie_transfer_settings set
      worker_count=coalesce((p_payload->>'worker_count')::integer,worker_count),
      continuous=coalesce((p_payload->>'continuous')::boolean,continuous),
      max_storage_bytes=case when p_payload ? 'max_storage_bytes'
        then (p_payload->>'max_storage_bytes')::bigint else max_storage_bytes end,
      current_run_id=null,updated_at=now(),updated_by=auth.uid() where singleton;
  elsif p_action in ('pause','stop') then
    update strima_admin.movie_transfer_settings set
      desired_state=case when p_action='pause' then 'paused' else 'stopped' end,
      current_run_id=case when p_action='stop' then null else current_run_id end,
      updated_at=now(),updated_by=auth.uid() where singleton;
  elsif p_action='start' then
    if cfg.max_storage_bytes is not null then
      raise exception 'The configured storage limit is not supported by this worker yet';
    end if;
    select count(*) into live_workers from strima_admin.movie_transfer_workers
      where connection_ready and last_heartbeat>now()-interval '90 seconds' and status in ('idle','busy');
    if live_workers=0 then raise exception 'The transfer worker and Bunny connection must be online'; end if;
    if cfg.desired_state<>'running' then
      if cfg.desired_state='stopped' and exists (
        select 1 from strima_admin.movie_transfer_jobs
        where status in ('claimed','transferring','processing','verifying') and lease_until>now()
      ) then raise exception 'Previous workers are stopping; try again shortly'; end if;
      if not cfg.continuous then
        run_id:=case when cfg.desired_state='paused' then cfg.current_run_id else null end;
        if run_id is null then
          run_id:=gen_random_uuid();
          with selected as (
            select id from strima_admin.movie_transfer_jobs
            where (status in ('queued','retry_wait') and available_at<=now())
               or (status in ('claimed','transferring','processing','verifying') and lease_until<=now())
            order by priority desc,created_at,id for update skip locked limit cfg.worker_count
          )
          update strima_admin.movie_transfer_jobs j set batch_run_id=run_id
            from selected where j.id=selected.id;
          get diagnostics assigned = row_count;
          if assigned=0 then raise exception 'Queue a movie before starting transfers'; end if;
        end if;
      else
        if not exists(select 1 from strima_admin.movie_transfer_jobs
          where status in ('queued','retry_wait','claimed','transferring','processing','verifying')) then
          raise exception 'Queue a movie before starting transfers';
        end if;
        run_id:=null;
      end if;
      update strima_admin.movie_transfer_settings set desired_state='running',current_run_id=run_id,
        updated_at=now(),updated_by=auth.uid() where singleton;
    end if;
  elsif p_action<>'overview' then raise exception 'Unknown transfer action';
  end if;

  select * into cfg from strima_admin.movie_transfer_settings where singleton;
  select coalesce(jsonb_object_agg(status,n),'{}'::jsonb) into job_counts
    from (select status,count(*) n from strima_admin.movie_transfer_jobs group by status) j;
  select count(*) into live_workers from strima_admin.movie_transfer_workers
    where connection_ready and last_heartbeat>now()-interval '90 seconds' and status in ('idle','busy');
  select count(*) into pending from strima_admin.movie_transfer_jobs
    where status in ('queued','retry_wait','claimed','transferring','processing','verifying');
  return jsonb_build_object('settings',to_jsonb(cfg),'job_counts',job_counts,
    'live_workers',live_workers,'start_enabled',live_workers>0 and pending>0 and cfg.max_storage_bytes is null);
end $f$;

revoke all on function public.strima_studio_transfer_control(text,jsonb) from public,anon;
grant execute on function public.strima_studio_transfer_control(text,jsonb) to authenticated;
