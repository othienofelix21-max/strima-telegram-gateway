-- Worker-side queue primitives. Apply only after a configured worker has been
-- tested in isolation. These functions are not callable by app users.
alter table strima_admin.movie_transfer_jobs
  add column if not exists tus_upload_url text,
  add column if not exists source_etag text,
  add column if not exists create_inflight boolean not null default false,
  add column if not exists session_inflight boolean not null default false,
  add column if not exists batch_run_id uuid;

alter table strima_admin.movie_transfer_settings
  add column if not exists current_run_id uuid;

alter table strima_admin.movie_transfer_workers
  add column if not exists connection_ready boolean not null default false;

create or replace function public.strima_transfer_worker_heartbeat(
  p_worker_id text, p_ready boolean default false
) returns jsonb language plpgsql security definer set search_path = '' as $f$
declare cfg strima_admin.movie_transfer_settings%rowtype;
begin
  if p_worker_id is null or length(p_worker_id) not between 1 and 120 then
    raise exception 'Invalid worker identifier';
  end if;
  insert into strima_admin.movie_transfer_workers(worker_id,status,last_heartbeat,connection_ready)
  values(p_worker_id, case when p_ready then 'idle' else 'error' end,now(),coalesce(p_ready,false))
  on conflict(worker_id) do update set last_heartbeat=now(),
    connection_ready=excluded.connection_ready,
    status=case when strima_admin.movie_transfer_workers.job_id is not null and excluded.connection_ready
      then 'busy' else excluded.status end;
  select * into cfg from strima_admin.movie_transfer_settings where singleton;
  return jsonb_build_object('desired_state',cfg.desired_state,
    'worker_count',cfg.worker_count,'continuous',cfg.continuous);
end $f$;

create or replace function public.strima_transfer_worker_claim(p_worker_id text)
returns jsonb language plpgsql security definer set search_path = '' as $f$
declare cfg strima_admin.movie_transfer_settings%rowtype; job strima_admin.movie_transfer_jobs%rowtype;
  title text; active_count integer;
begin
  perform pg_advisory_xact_lock(hashtext('strima-movie-transfer-concurrency'));
  select * into cfg from strima_admin.movie_transfer_settings where singleton;
  if cfg.desired_state <> 'running' or not exists (
    select 1 from strima_admin.movie_transfer_workers w where w.worker_id=p_worker_id
      and w.connection_ready and w.last_heartbeat > now()-interval '90 seconds'
  ) then return null; end if;

  -- A provider request may have succeeded even if its response was lost.
  -- Never create a second Bunny object/session automatically in that case.
  update strima_admin.movie_transfer_jobs set status='needs_review',
    last_error='Provider response was interrupted; review the existing Bunny item before retrying.',
    lease_owner=null,lease_token=null,lease_until=null,updated_at=now()
  where status in ('claimed','transferring') and lease_until <= now()
    and ((create_inflight and bunny_video_id is null) or session_inflight);

  update strima_admin.movie_transfer_jobs j set status='needs_review',
    last_error='The source or Bunny ID changed before transfer.',
    lease_owner=null,lease_token=null,lease_until=null,updated_at=now()
  where j.status in ('queued','retry_wait')
    and (not exists (
      select 1 from public.movies m where m.id=j.movie_id
        and m.telegram_channel_id=j.source_channel_id and m.telegram_message_id=j.source_message_id
        and nullif(btrim(m.bunny_stream_video_id),'') is null
    ));

  select count(*) into active_count from strima_admin.movie_transfer_jobs
  where status in ('claimed','transferring','processing','verifying') and lease_until > now();
  if active_count >= cfg.worker_count then return null; end if;

  select j.* into job from strima_admin.movie_transfer_jobs j
  where (cfg.continuous or j.batch_run_id=cfg.current_run_id)
    and ((j.status in ('queued','retry_wait') and j.available_at<=now())
      or (j.status in ('claimed','transferring','processing','verifying') and j.lease_until<=now()))
  order by j.priority desc,j.created_at,j.id
  for update skip locked limit 1;
  if not found then
    if not cfg.continuous and cfg.current_run_id is not null and not exists (
      select 1 from strima_admin.movie_transfer_jobs j
      where j.batch_run_id=cfg.current_run_id and j.status in
        ('queued','retry_wait','claimed','transferring','processing','verifying')
    ) then
      update strima_admin.movie_transfer_settings set desired_state='stopped',current_run_id=null,
        updated_at=now() where singleton and current_run_id=cfg.current_run_id;
    end if;
    return null;
  end if;
  update strima_admin.movie_transfer_jobs j set
    status=case when j.status in ('processing','verifying') then j.status else 'claimed' end,
    lease_owner=p_worker_id,lease_token=gen_random_uuid(),lease_until=now()+interval '2 minutes',
    attempt_count=j.attempt_count+1,updated_at=now()
  where j.id=job.id returning j.* into job;
  update strima_admin.movie_transfer_workers set status='busy',job_id=job.id,last_heartbeat=now()
    where worker_id=p_worker_id;
  select m.title into title from public.movies m where m.id=job.movie_id;
  return to_jsonb(job) || jsonb_build_object('title',title);
end $f$;

create or replace function public.strima_transfer_worker_event(
  p_job_id uuid, p_worker_id text, p_lease_token uuid, p_event text,
  p_data jsonb default '{}'::jsonb
) returns jsonb language plpgsql security definer set search_path = '' as $f$
declare job strima_admin.movie_transfer_jobs%rowtype; cfg strima_admin.movie_transfer_settings%rowtype;
  amount bigint; size_value bigint; value text;
begin
  select * into job from strima_admin.movie_transfer_jobs
  where id=p_job_id and lease_owner=p_worker_id and lease_token=p_lease_token
    and lease_until>now() for update;
  if not found then raise exception 'Transfer lease is no longer valid' using errcode='42501'; end if;
  select * into cfg from strima_admin.movie_transfer_settings where singleton;
  update strima_admin.movie_transfer_workers set last_heartbeat=now(),status='busy',job_id=p_job_id
    where worker_id=p_worker_id;

  if p_event='heartbeat' then
    update strima_admin.movie_transfer_jobs set lease_until=now()+interval '2 minutes',updated_at=now()
      where id=p_job_id;
  elsif p_event='source' then
    size_value=(p_data->>'total_bytes')::bigint; value=p_data->>'etag';
    if size_value is null or size_value<=0 or nullif(value,'') is null then
      raise exception 'Source size and identity are required';
    end if;
    if (job.total_bytes is not null and job.total_bytes<>size_value)
       or (job.source_etag is not null and job.source_etag<>value) then
      raise exception 'Telegram source changed during transfer';
    end if;
    update strima_admin.movie_transfer_jobs set total_bytes=size_value,source_etag=value,
      lease_until=now()+interval '2 minutes',updated_at=now() where id=p_job_id;
  elsif p_event='begin_creation' then
    if job.bunny_video_id is not null or job.create_inflight then raise exception 'Video creation already started'; end if;
    update strima_admin.movie_transfer_jobs set create_inflight=true,lease_until=now()+interval '2 minutes',
      updated_at=now() where id=p_job_id;
  elsif p_event='created' then
    value=p_data->>'video_id';
    if not job.create_inflight or value is null or value !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
      raise exception 'Invalid Bunny video identifier';
    end if;
    update strima_admin.movie_transfer_jobs set bunny_video_id=value,create_inflight=false,
      lease_until=now()+interval '2 minutes',updated_at=now() where id=p_job_id;
  elsif p_event='begin_session' then
    if job.bunny_video_id is null or job.tus_upload_url is not null or job.session_inflight then
      raise exception 'Upload session cannot be started';
    end if;
    update strima_admin.movie_transfer_jobs set session_inflight=true,
      lease_until=now()+interval '2 minutes',updated_at=now() where id=p_job_id;
  elsif p_event='session' then
    value=p_data->>'url';
    if not job.session_inflight or value is null or value !~ '^https://video[.]bunnycdn[.]com/tusupload/' then
      raise exception 'Invalid upload session';
    end if;
    update strima_admin.movie_transfer_jobs set tus_upload_url=value,session_inflight=false,
      status='transferring',lease_until=now()+interval '2 minutes',updated_at=now() where id=p_job_id;
  elsif p_event='progress' then
    amount=(p_data->>'transferred_bytes')::bigint;
    if amount is null or amount<0 or job.total_bytes is null or amount>job.total_bytes then
      raise exception 'Invalid transfer progress';
    end if;
    update strima_admin.movie_transfer_jobs set transferred_bytes=amount,status='transferring',
      lease_until=now()+interval '2 minutes',updated_at=now() where id=p_job_id;
  elsif p_event='processing' then
    if job.total_bytes is null or job.transferred_bytes<>job.total_bytes or job.bunny_video_id is null then
      raise exception 'Upload is not complete';
    end if;
    update strima_admin.movie_transfer_jobs set status='processing',
      lease_until=now()+interval '2 minutes',updated_at=now() where id=p_job_id;
  elsif p_event in ('retry','release','review') then
    update strima_admin.movie_transfer_jobs set
      status=case when p_event='review' or create_inflight or session_inflight then 'needs_review'
        when p_event='retry' and attempt_count>=5 then 'failed'
        when job.status in ('processing','verifying') then job.status else 'retry_wait' end,
      available_at=case when p_event='release' then now() else now()+interval '2 minutes' end,
      last_error=left(coalesce(p_data->>'message',''),500),
      lease_owner=null,lease_token=null,
      lease_until=case when p_event <> 'review' and not create_inflight and not session_inflight
        and not (p_event='retry' and attempt_count>=5) and job.status in ('processing','verifying')
        then case when p_event='release' then now() else now()+interval '2 minutes' end else null end,
      updated_at=now() where id=p_job_id;
    update strima_admin.movie_transfer_workers set status='idle',job_id=null,last_heartbeat=now()
      where worker_id=p_worker_id;
  elsif p_event='verified' then
    if job.bunny_video_id is null or job.status not in ('processing','verifying') then
      raise exception 'Video is not ready for verification';
    end if;
    -- Preserve existing playback until the real app's Bunny route has been
    -- tested end to end; the verified Bunny ID remains on the transfer record.
    update strima_admin.movie_transfer_jobs set status='needs_review',verified_at=now(),
      lease_owner=null,lease_token=null,lease_until=null,
      last_error='Bunny copy verified; the playback switch is not enabled.',updated_at=now()
      where id=p_job_id;
    update strima_admin.movie_transfer_workers set status='idle',job_id=null,last_heartbeat=now()
      where worker_id=p_worker_id;
  else
    raise exception 'Unknown worker event';
  end if;
  return jsonb_build_object('desired_state',cfg.desired_state);
end $f$;

revoke all on function public.strima_transfer_worker_heartbeat(text,boolean) from public,anon,authenticated;
revoke all on function public.strima_transfer_worker_claim(text) from public,anon,authenticated;
revoke all on function public.strima_transfer_worker_event(uuid,text,uuid,text,jsonb) from public,anon,authenticated;
grant execute on function public.strima_transfer_worker_heartbeat(text,boolean) to service_role;
grant execute on function public.strima_transfer_worker_claim(text) to service_role;
grant execute on function public.strima_transfer_worker_event(uuid,text,uuid,text,jsonb) to service_role;
