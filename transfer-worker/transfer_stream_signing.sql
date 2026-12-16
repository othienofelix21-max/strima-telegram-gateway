-- Staged Stream signing. This does not enable Bunny CDN security or publication.
-- The existing gateway signing behavior remains unchanged.
alter table strima_admin.transfer_publication_libraries
  add column if not exists signing_enabled boolean not null default false;

insert into strima_admin.transfer_publication_libraries
  (library_id, playback_host, vault_key_name, signing_enabled, enabled)
values (719372, 'vz-c52e2f69-1c6.b-cdn.net', 'strima_bunny_rav_stream_token_key', false, false)
on conflict (library_id) do nothing;

create or replace function private.strima_stream_signed_media_url(p_url text)
returns text language plpgsql stable set search_path='' as $f$
declare cfg strima_admin.transfer_publication_libraries%rowtype;
  v_key text; v_guid text; v_filename text; v_dir text; v_exp bigint; v_sig text;
begin
  if p_url is null then return null; end if;
  select * into cfg from strima_admin.transfer_publication_libraries
    where signing_enabled and p_url like ('https://' || playback_host || '/%') limit 1;
  if not found then return p_url; end if;
  -- Never sign an arbitrary destination or path; only the configured host and
  -- a Bunny video directory, plus its playlist or MP4 fallback, are accepted.
  if p_url !~* ('^https://' || replace(cfg.playback_host,'.','[.]') || '/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/(playlist[.]m3u8|play_[0-9]+p[.]mp4)$') then
    raise exception using errcode='55000',message='Unsupported Bunny playback address';
  end if;
  v_guid:=split_part(p_url,'/',4); v_filename:=split_part(p_url,'/',5);
  select decrypted_secret into v_key from vault.decrypted_secrets where name=cfg.vault_key_name;
  if v_key is null or length(v_key)<16 then
    raise exception using errcode='55000',message='Bunny Stream signing is not configured';
  end if;
  v_dir:='/' || v_guid || '/';
  v_exp:=floor(extract(epoch from now()))::bigint+21600;
  v_sig:='HS256-' || translate(encode(extensions.hmac(convert_to(v_dir || v_exp::text || 'token_path=' || v_dir,'UTF8'),
    convert_to(v_key,'UTF8'),'sha256'),'base64'),'+/=','-_');
  return 'https://' || cfg.playback_host || '/bcdn_token=' || v_sig || '&expires=' || v_exp::text ||
    '&token_path=%2F' || v_guid || '%2F/' || v_guid || '/' || v_filename;
end $f$;
revoke all on function private.strima_stream_signed_media_url(text) from public,anon,authenticated;

create or replace function private.strima_live_media_url(p_url text)
returns text language plpgsql stable set search_path='' as $f$
declare v_key text;v_path text;v_expires bigint;
begin
  if p_url is null then return null; end if;
  if p_url !~ '^https://mc-p2ku5nz4qw[.]bunny[.]run/' then
    return private.strima_stream_signed_media_url(p_url);
  end if;
  select s.decrypted_secret into v_key from vault.decrypted_secrets s
    where s.name='strima_bunny_live_token_key';
  if not found then return p_url; end if;
  if v_key is null or length(v_key)<16 or
    p_url !~ '^https://mc-p2ku5nz4qw[.]bunny[.]run/(movie|download)/[1-9][0-9]{0,19}$' then
    raise exception using errcode='55000',message='Video signing is not configured correctly';
  end if;
  v_path:=substring(p_url from '^https://mc-p2ku5nz4qw[.]bunny[.]run(/.*)$');
  v_expires:=floor(extract(epoch from now()))::bigint+21600;
  return p_url || '?token=' || private.strima_bunny_advanced_token(v_key,v_path,v_expires) ||
    '&expires=' || v_expires::text;
end $f$;
revoke all on function private.strima_live_media_url(text) from public,anon,authenticated;

-- Only the background worker, holding an unexpired lease, can retrieve its
-- own playlist. The URL itself is short-lived after Stream signing is enabled.
create or replace function public.strima_transfer_worker_playback_url(
  p_job_id uuid,p_worker_id text,p_lease_token uuid)
returns jsonb language plpgsql stable security definer set search_path='' as $f$
declare job strima_admin.movie_transfer_jobs%rowtype;cfg strima_admin.transfer_publication_libraries%rowtype;u text;
begin
  select * into job from strima_admin.movie_transfer_jobs
    where id=p_job_id and lease_owner=p_worker_id and lease_token=p_lease_token and lease_until>now();
  if not found or job.status not in ('processing','verifying') or job.bunny_video_id is null then
    raise exception using errcode='42501',message='Transfer lease or processing state is invalid';
  end if;
  select * into cfg from strima_admin.transfer_publication_libraries where library_id=job.destination_library_id;
  if not found then raise exception using errcode='55000',message='Bunny library is not configured'; end if;
  u:='https://' || cfg.playback_host || '/' || job.bunny_video_id || '/playlist.m3u8';
  return jsonb_build_object('playback_url',private.strima_live_media_url(u));
end $f$;
revoke all on function public.strima_transfer_worker_playback_url(uuid,text,uuid) from public,anon,authenticated;
grant execute on function public.strima_transfer_worker_playback_url(uuid,text,uuid) to service_role;
