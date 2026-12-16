-- Exercise queue controls and recovery in a transaction that is rolled back.
do $test$
declare owner_id uuid; movie_ids uuid[]; first_job jsonb; second_job jsonb; resumed jsonb;
  token uuid; jid uuid; result jsonb; n integer;
begin
  select p.id into owner_id from public.profiles p join auth.users u on u.id=p.id
    where p.role='super_admin' and not p.is_blocked limit 1;
  if owner_id is null then raise exception 'No owner account found for transaction test'; end if;
  perform set_config('request.jwt.claims',jsonb_build_object('sub',owner_id,'role','authenticated')::text,true);
  select array_agg(id) into movie_ids from (
    select m.id from public.movies m
    where m.telegram_channel_id is not null and m.telegram_message_id is not null
      and nullif(btrim(m.bunny_stream_video_id),'') is null
      and not exists(select 1 from strima_admin.movie_transfer_jobs j where j.movie_id=m.id)
    order by m.id limit 3
  ) m;
  if coalesce(array_length(movie_ids,1),0)<>3 then raise exception 'Need three candidate movies'; end if;
  insert into strima_admin.movie_transfer_jobs(movie_id,source_channel_id,source_message_id,
    destination_library_id,approved_by)
    select m.id,m.telegram_channel_id,m.telegram_message_id,719372,owner_id
    from public.movies m where m.id=any(movie_ids);
  perform public.strima_studio_transfer_control('configure','{"worker_count":2,"continuous":false}'::jsonb);
  begin
    perform public.strima_studio_transfer_control('start','{}');
    raise exception 'Start incorrectly accepted an offline worker';
  exception when raise_exception then
    if sqlerrm not like '%must be online%' then raise; end if;
  end;
  perform public.strima_transfer_worker_heartbeat('test-slot-1',true);
  perform public.strima_transfer_worker_heartbeat('test-slot-2',true);
  perform public.strima_studio_transfer_control('start','{}');
  first_job:=public.strima_transfer_worker_claim('test-slot-1');
  second_job:=public.strima_transfer_worker_claim('test-slot-2');
  if first_job is null or second_job is null or first_job->>'id'=second_job->>'id' then
    raise exception 'Batch did not claim two distinct jobs';
  end if;
  if public.strima_transfer_worker_claim('test-slot-1') is not null then
    raise exception 'Batch exceeded concurrency';
  end if;
  jid:=(first_job->>'id')::uuid; token:=(first_job->>'lease_token')::uuid;
  perform public.strima_transfer_worker_event(jid,'test-slot-1',token,'source','{"total_bytes":4,"etag":"test"}');
  perform public.strima_transfer_worker_event(jid,'test-slot-1',token,'begin_creation','{}');
  perform public.strima_transfer_worker_event(jid,'test-slot-1',token,'created','{"video_id":"11111111-1111-4111-8111-111111111111"}');
  perform public.strima_transfer_worker_event(jid,'test-slot-1',token,'begin_session','{}');
  perform public.strima_transfer_worker_event(jid,'test-slot-1',token,'session','{"url":"https://video.bunnycdn.com/tusupload/test"}');
  perform public.strima_transfer_worker_event(jid,'test-slot-1',token,'progress','{"transferred_bytes":4}');
  perform public.strima_transfer_worker_event(jid,'test-slot-1',token,'processing','{}');
  perform public.strima_transfer_worker_event(jid,'test-slot-1',token,'release','{}');
  resumed:=public.strima_transfer_worker_claim('test-slot-1');
  if resumed is null or resumed->>'id'<>jid::text or resumed->>'status'<>'processing' then
    raise exception 'Processing did not resume after release';
  end if;
  perform public.strima_transfer_worker_event(jid,'test-slot-1',(resumed->>'lease_token')::uuid,'review','{}');
  if public.strima_transfer_worker_claim('test-slot-1') is not null then
    raise exception 'Single batch incorrectly claimed a third job';
  end if;
  perform public.strima_transfer_worker_event((second_job->>'id')::uuid,'test-slot-2',
    (second_job->>'lease_token')::uuid,'review','{}');
  perform public.strima_transfer_worker_claim('test-slot-1');
  select count(*) into n from strima_admin.movie_transfer_settings where singleton and desired_state='stopped';
  if n<>1 then raise exception 'Single batch did not stop after finishing'; end if;
  if has_function_privilege('anon','public.strima_transfer_worker_claim(text)','execute')
    or has_function_privilege('authenticated','public.strima_transfer_worker_claim(text)','execute')
    or not has_function_privilege('service_role','public.strima_transfer_worker_claim(text)','execute') then
    raise exception 'Worker RPC permissions are incorrect';
  end if;
  raise notice 'Owner gating, batch size, concurrency, processing resume, and worker permissions passed';
end $test$;
