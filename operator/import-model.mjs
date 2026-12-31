// Standalone browser module. All data and access checks come from the host.
export function details(f, info, channel){
  const raw = String(f.title||f.filename||'').replace(/\.(mkv|mp4|webm|avi|m4v)$/i,'').replace(/[._]+/g,' ').trim();
  const match = raw.match(/(?:season|s)\s*0*(\d{1,3})[\s-]*(?:episode|ep|e|pe)\s*0*(\d{1,4})(?!\d)/i);
  const num = match?.[2]||raw.match(/\b(?:episode|ep|pe|e)\s*0*(\d{1,4})(?!\d)/i)?.[1];
  const title = raw.replace(/\b(480p|720p|1080p|2160p|WEB[- ]?DL|x26[45]|BluRay)\b/ig,'').replace(/\s+/g,' ').trim();
  const type = f.kind||(num||f.suggested_kind==='episode'?'episode':'movie');
  const normal = s=>String(s||'').toLowerCase().replace(/[^\p{L}\p{N}]+/gu,' ').trim();
  const seriesName = normal(match?raw.slice(0,match.index):'');
  const matches = (info.series||[]).filter(x=>seriesName && normal(x.title)===seriesName &&
    (channel.alias!=='originals'||!x.vj));
  const series = f.series_id||(matches.length===1?matches[0].id:'');
  const season = f.season_id||info.series?.find(x=>x.id===series)?.seasons?.find(x=>Number(x.number)===Number(match?.[1]))?.id||'';
  const vjs = (info.vjs||[]).filter(v=>(' '+normal(title)+' ').includes(' '+normal(v.name)+' '));
  return {id:f.id||'',message:f.message_id,bytes:f.size_bytes,revision:f.revision||null,kind:type,title:f.catalog_title||title,
    category:f.category_id||'',vj:channel.alias==='originals'?'':f.vj_id||(!f.id&&vjs.length===1?vjs[0].id:''),
    episode:f.episode_number||num||'',year:f.release_year||raw.match(/\b(19\d{2}|20[0-2]\d)\b/)?.[1]||'',
    series,season,poster:f.art||'',banner:f.banner||'',description:f.description||''};
}

export const selectable = f=>Boolean(f.valid && (!f.id||f.direct&&f.status==='draft'));
export function canRun(action, files, dirty, paused){
  if(!files.length||files.length>24||!files.every(selectable))return false;
  if(action==='save')return true;
  if(dirty)return false;
  if(action==='verify')return true;
  if(!files.every(f=>f.id&&f.ready&&f.status==='draft'))return false;
  return action==='publish'||action==='bunny'&&paused===true;
}

export function payload(m){
  const copy={...m};
  if(m.kind==='episode'){
    for(const k of ['banner','vj','year','category'])delete copy[k];
  }else{
    for(const k of ['episode','series','season'])delete copy[k];
  }
  return copy;
}

