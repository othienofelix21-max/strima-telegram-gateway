// STRIMA Studio integration component. Requires the Studio's existing authenticated
// Supabase client. Never pass a service-role key to this browser module.
export function mountTransferDashboard(root, supabase) {
  const host = document.createElement('section');
  root.append(host);
  const shadow = host.attachShadow({mode:'open'});
  const style = document.createElement('style');
  style.textContent = `
    :host{display:block;color:#161616;font:14px system-ui,sans-serif}
    *{box-sizing:border-box} main{background:#f6f6f6;padding:20px;border-radius:12px}
    h2,h3,p{margin:0 0 12px} h2{font-size:24px} h3{font-size:16px}
    .panel{background:white;border:1px solid #ddd;padding:16px;border-radius:10px;margin:12px 0}
    .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px}
    .metric{border:1px solid #ddd;padding:12px;border-radius:8px}
    .metric strong{display:block;font-size:25px;margin-top:6px}
    .controls{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
    button,input,select{font:inherit;padding:9px 12px;border:1px solid #bbb;border-radius:6px}
    button{background:#151515;color:white;cursor:pointer} button:disabled{opacity:.45;cursor:not-allowed}
    input,select{background:white;color:#111;max-width:100%}
    .scroll{overflow:auto} table{border-collapse:collapse;width:100%}
    th,td{padding:10px;text-align:left;border-bottom:1px solid #eee;white-space:nowrap}
    .notice{border-left:3px solid #555;padding:10px;background:#eee;margin:10px 0}
    .error{color:#a41919} small{color:#555} label{display:inline-flex;gap:6px;align-items:center}
  `;
  shadow.append(style);
  const el=(tag,value,cls)=>{const n=document.createElement(tag);if(value!=null)n.textContent=String(value);if(cls)n.className=cls;return n};
  const main=el('main');shadow.append(main);
  const title=el('h2','Upload Manager');main.append(title,el('p','Telegram → Bunny Stream'));
  const notice=el('div','Loading transfer status…','notice');notice.setAttribute('role','status');main.append(notice);
  const error=el('p',null,'error');error.setAttribute('role','alert');main.append(error);
  const stats=el('div',null,'grid');main.append(stats);
  const config=el('div',null,'panel');main.append(config);config.append(el('h3','Worker settings'));
  const controls=el('div',null,'controls');config.append(controls);
  const count=el('select');count.setAttribute('aria-label','Concurrent workers');
  for(let i=1;i<=10;i++){const o=el('option',i);o.value=String(i);count.append(o)}
  const continuous=el('input');continuous.type='checkbox';const label=el('label','Continuous mode');label.prepend(continuous);
  const save=el('button','Save settings'),pause=el('button','Pause'),stop=el('button','Stop'),start=el('button','Start transfers'),refresh=el('button','Refresh');
  start.disabled=true;start.title='Cloud engine must be connected and verified';
  controls.append(count,label,save,pause,stop,start,refresh);
  config.append(el('small','Start is disabled. Saving settings does not start paid uploads.'));
  const candidates=el('div',null,'panel');main.append(candidates);candidates.append(el('h3','Telegram-linked movies without a Bunny ID'));
  const search=el('input');search.placeholder='Search movie title';search.setAttribute('aria-label','Search movie title');
  const find=el('button','Search');const prev=el('button','Previous');const next=el('button','Next');const page=el('span','Page 1');const tools=el('div',null,'controls');tools.append(search,find,prev,next,page);candidates.append(tools);
  const candidateRows=el('div',null,'scroll');candidates.append(candidateRows);
  const jobs=el('div',null,'panel');main.append(jobs);jobs.append(el('h3','Transfer jobs'));
  const filter=el('select');filter.setAttribute('aria-label','Job status');
  for(const s of ['all','queued','claimed','transferring','processing','verifying','completed','retry_wait','failed','needs_review','cancelled']){const o=el('option',s.replaceAll('_',' '));o.value=s;filter.append(o)}
  jobs.append(filter);const jobRows=el('div',null,'scroll');jobs.append(jobRows);
  let disposed=false, busy=false, offset=0, term='',cfg=null;
  const rpc=async(name,args={})=>{const {data,error}=await supabase.rpc(name,args);if(error)throw error;return data};
  const table=(where,headers,rows)=>{
    const t=el('table'),head=el('thead'),hr=el('tr'),body=el('tbody');
    for(const h of headers)hr.append(el('th',h));head.append(hr);t.append(head,body);
    for(const row of rows){const tr=el('tr');for(const item of row)tr.append(el('td',item??'—'));body.append(tr)}
    where.replaceChildren(t);if(!rows.length)where.append(el('p','No matching records.'));
  };
  function disable(){for(const b of [save,pause,stop,refresh,find,prev,next,count,continuous,filter])b.disabled=busy||!cfg;start.disabled=true;if(cfg&&!busy){prev.disabled=offset===0;save.disabled=cfg.settings.desired_state==='running';pause.disabled=cfg.settings.desired_state!=='running';stop.disabled=cfg.settings.desired_state==='stopped'}}
  async function load(){
    const [overview,ready,rows,queue]=await Promise.all([
      rpc('strima_studio_transfer_control',{p_action:'overview',p_payload:{}}),
      rpc('strima_studio_transfer_readiness'),
      rpc('strima_studio_transfer_candidates',{p_limit:25,p_offset:offset,p_search:term||null}),
      rpc('strima_studio_transfer_jobs',{p_status:filter.value==='all'?null:filter.value,p_limit:100,p_offset:0})
    ]);
    if(disposed)return;cfg=overview;
    notice.textContent='Engine: '+overview.settings.desired_state+' · '+overview.live_workers+' live workers · Start unavailable until deployment is verified.';
    count.value=String(overview.settings.worker_count);continuous.checked=overview.settings.continuous;
    stats.replaceChildren();for(const [k,v] of Object.entries({'Registered movies':ready.registered_movies,'Telegram linked':ready.telegram_linked,'Bunny IDs present':ready.bunny_id_present,'Current licence record':ready.telegram_without_bunny_id_and_current_license_record,'Queued':overview.job_counts?.queued??0,'Completed':overview.job_counts?.completed??0})){const m=el('div',k,'metric');m.append(el('strong',v));stats.append(m)}
    table(candidateRows,['Movie','Year','Licence record','Queue'],rows.map(r=>[r.title,r.release_year,r.current_license_record?'Present — verify scope':'Needs review',r.already_queued?'Existing job':'Not queued']));
    table(jobRows,['Movie','Status','Attempts','Transferred bytes','Total bytes'],queue.map(r=>[r.title,r.status,r.attempt_count,r.transferred_bytes,r.total_bytes]));
    page.textContent='Page '+(Math.floor(offset/25)+1);next.dataset.hasMore=String(rows.length===25);
  }
  async function run(fn){if(busy||disposed)return;busy=true;error.textContent='';disable();try{await fn()}catch(e){if(!disposed){error.textContent=e?.message||'Operation failed';if(!cfg)notice.textContent='Unable to access the transfer dashboard.'}}finally{busy=false;if(!disposed){disable();if(next.dataset.hasMore==='false')next.disabled=true;if(!cfg)refresh.disabled=false}}}
  refresh.onclick=()=>run(load);
  save.onclick=()=>run(async()=>{await rpc('strima_studio_transfer_control',{p_action:'configure',p_payload:{worker_count:Number(count.value),continuous:continuous.checked}});await load()});
  pause.onclick=()=>run(async()=>{await rpc('strima_studio_transfer_control',{p_action:'pause',p_payload:{}});await load()});
  stop.onclick=()=>run(async()=>{await rpc('strima_studio_transfer_control',{p_action:'stop',p_payload:{}});await load()});
  find.onclick=()=>run(async()=>{term=search.value.trim();offset=0;await load()});
  search.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();find.click()}};
  prev.onclick=()=>run(async()=>{offset=Math.max(0,offset-25);await load()});
  next.onclick=()=>run(async()=>{offset+=25;await load()});
  filter.onchange=()=>run(load);
  run(load);
  return ()=>{disposed=true;host.remove()};
}
