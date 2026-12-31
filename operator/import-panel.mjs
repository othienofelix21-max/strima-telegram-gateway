// Pass owner-scoped callbacks. Never pass credentials to this component.
import {details,canRun,selectable,payload} from './import-model.mjs';

export async function mountChannelImport(target,{run,verify,confirm:ask=msg=>window.confirm(msg)}){
 const root=document.createElement('section');
 root.className='channel-import';
 target.replaceChildren(root);
 const add=(p,t,cls='',text='')=>{const n=document.createElement(t);n.className=cls;n.textContent=text;p.append(n);return n};
 const btn=(p,label,fn)=>{const b=add(p,'button','',label);b.type='button';b.onclick=fn;return b};
 const field=(p,name,value='',type='text',opts=null)=>{
   const l=add(p,'label','ci-field',name),x=add(l,opts?'select':'input');
   if(opts){for(const [v,t] of opts)add(x,'option','',t).value=v}
   else x.type=type;
   x.value=value??'';return x;
 };
 const pairs=(arr,empty)=>[['',empty],...(arr||[]).map(x=>[x.id,x.name])];
 const alive=()=>root.isConnected&&target.contains(root);
 const notice=add(root,'p','ci-feedback','Loading your channels…');
 notice.setAttribute('role','status');
 function tell(msg,bad=false){notice.textContent=msg;notice.classList.toggle('ci-warn',bad)}
 let overview,channel,q='',offset=0,dirty=new Set(),busy=false,files=[],selected=new Set(),models=new Map();
 try{overview=await run('overview',{});if(!overview.channels?.length)throw Error('No storage channels are connected.')}
 catch(e){tell(e.message,true);return}
 if(!alive())return;
 channel=overview.channels[0];
 const channels=add(root,'div','ci-channels');
 const filters=add(root,'div','ci-flex'), search=field(filters,'Title, filename or post number','','search');
 const host=field(filters,'Separate gateway hostname');
 host.placeholder='mc-….bunny.run';
 const actions=add(root,'div','ci-flex ci-actions'),log=add(root,'div','ci-log'),list=add(root,'div','ci-list'),pages=add(root,'div','ci-flex');
 const lock=on=>{busy=on;for(const e of [channels,filters,actions,list,pages])e.inert=on};
 const selectedFiles=()=>files.filter(f=>selected.has(f.message_id));
 const buttons={};
 const go=(c,term,page)=>{
   if(busy||dirty.size&&!ask('Leave unsaved changes on this page?'))return;
   if(c!==channel)host.value=c.host||'';
   channel=c;q=term;search.value=q;offset=page;fetchRows();
 };
 btn(filters,'Search',()=>go(channel,search.value.trim(),0));
 search.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();go(channel,search.value.trim(),0)}};
 for(const c of overview.channels){
   const b=btn(channels,'',()=>go(c,'',0));b.dataset.alias=c.alias;
   add(b,'span','',c.name);add(b,'strong','',Number(c.files).toLocaleString()+' videos');
   add(b,'small','',c.scan?'Scanned '+new Date(c.scan).toLocaleString():'Awaiting first scan');
 }
 const all=btn(actions,'Select page',()=>{
   const boxes=list.querySelectorAll('.ci-select:not(:disabled)');
   const on=[...boxes].some(x=>!x.checked);
   for(const x of boxes){x.checked=on;x.onchange()}
 });
 for(const [key,label] of Object.entries({save:'Save drafts',verify:'Verify files',bunny:'Queue for Bunny',publish:'Publish selected'}))
   buttons[key]=btn(actions,label,()=>submit(key));
 const counter=add(actions,'strong','ci-count');
 const help=add(root,'p','ci-help','Save the details as drafts first. File verification leaves publication unchanged. Queue for Bunny adds a job to a paused upload queue. Select playback in Upload manager.');
 root.insertBefore(help,log);
 function sync(){
   const rows=selectedFiles();
   for(const [key,b] of Object.entries(buttons))b.disabled=!canRun(key,rows,dirty.size>0,overview.paused);
   buttons.verify.hidden=channel.alias==='members';
   host.parentElement.hidden=buttons.verify.hidden;
   buttons.bunny.title=overview.paused?'Queue verified drafts for optional Bunny playback':'Pause Bunny uploads in Upload manager before queuing';
   buttons.publish.title='Select saved drafts with linked Telegram downloads';
   all.textContent=rows.length&&rows.length===files.filter(selectable).length?'Deselect page':'Select page';
   counter.textContent=rows.length+' selected'+(dirty.size?' · '+dirty.size+' edited':'');
 }
 function paint(f,open){
   const m=models.get(f.message_id),row=add(list,'article','ci-row'),head=add(row,'div','ci-head');
   const box=add(head,'input','ci-select');box.type='checkbox';box.disabled=!selectable(f);box.checked=selected.has(f.message_id);
   box.setAttribute('aria-label','Select '+m.title);
   box.onchange=()=>{if(box.checked)selected.add(f.message_id);else selected.delete(f.message_id);sync()};
   const summary=add(head,'div','ci-summary');
   add(summary,'strong','',m.title||'Post '+m.message);
   add(summary,'small','','#'+m.message+' · '+(m.bytes?(m.bytes/1048576).toFixed(1)+' MB':'Unknown size')+(f.duration_seconds?' · '+Math.ceil(f.duration_seconds/60)+' min':'')+' · '+(f.status||'New file'));
   const status=add(head,'div','ci-route');
   add(status,'span','','Play · '+(f.provider||'Unset'));
   add(status,'small',f.ready?'ci-ready':'',!f.valid?'Check source':f.ready?'Download · Telegram':f.direct?'Needs file check':'Linked elsewhere');
   if(box.disabled){add(row,'small','ci-note',!f.valid?'No usable video indexed':!f.direct?'Imported from this post. Existing playback is preserved.':f.status==='published'?'Already published':'Review in Upload manager');return}
   const d=add(row,'details');d.open=open;add(d,'summary','',f.id?'Review draft':m.kind==='episode'?'Prepare episode':'Prepare movie');
   const form=add(d,'div','ci-form');
   const edit=(p,key,label,type='text',opts=null)=>{
     const x=field(p,label,m[key],type,opts);
     x.oninput=()=>{m[key]=x.value;dirty.add(m.message);box.checked=true;box.onchange()};
     return x;
   };
   const kind=edit(form,'kind','Type','',[['movie','Movie'],['episode','Series episode']]);kind.disabled=!!f.id;
   edit(form,'title','Title').maxLength=200;
   const movies=add(form,'div','ci-subform'),episodes=add(form,'div','ci-subform');
   edit(movies,'category','Category','',pairs(overview.categories,'Choose category'));
   if(channel.alias!=='originals')edit(movies,'vj','VJ','',pairs(overview.vjs,'No VJ'));
   edit(movies,'year','Release year','number');edit(movies,'banner','Banner URL','url');
   const available=(overview.series||[]).filter(s=>channel.alias!=='originals'||!s.vj);
   const series=edit(episodes,'series','Series','',[['','Choose series'],...available.map(s=>[s.id,s.title+' · '+(overview.vjs?.find(v=>v.id===s.vj)?.name||'No VJ')])]);
   const season=edit(episodes,'season','Season','',[]);const episode=edit(episodes,'episode','Episode number','number');
   episode.min=1;episode.max=9999;
   const updateSeasons=()=>{
     season.replaceChildren();add(season,'option','','Choose season').value='';
     for(const s of available.find(x=>x.id===series.value)?.seasons||[])add(season,'option','','Season '+s.number+' · '+s.status).value=s.id;
     season.value=m.season;
   };
   series.onchange=()=>{m.season='';updateSeasons()};updateSeasons();
   if(f.id)series.disabled=season.disabled=episode.disabled=true;
   const showType=()=>{movies.hidden=m.kind!=='movie';episodes.hidden=m.kind!=='episode'};
   kind.onchange=showType;showType();
   edit(form,'poster','Poster URL','url');edit(form,'description','Synopsis').maxLength=4000;
 }
 async function fetchRows(keep=false){
   lock(true);
   const retain=keep?models:new Map();
   if(!keep){dirty.clear();selected.clear();log.replaceChildren()}
   list.replaceChildren();pages.replaceChildren();files=[];sync();
   for(const b of channels.children)b.setAttribute('aria-pressed',String(b.dataset.alias===channel.alias));
   tell('Reading Telegram inventory…');
   try{
    const res=await run('browse',{channel:channel.id,q,offset});if(!alive())return false;
    files=res.files;models=new Map();
    for(const f of files){
     const id=f.message_id;
     if(!selectable(f)){dirty.delete(id);selected.delete(id)}
     models.set(id,dirty.has(id)&&retain.has(id)?retain.get(id):details(f,overview,channel));
     paint(f,dirty.has(id));
    }
    if(!files.length)add(list,'p','ci-empty','No files match. Search another title or choose another channel.');
    btn(pages,'Previous',()=>go(channel,q,Math.max(0,offset-24))).disabled=offset===0;
    add(pages,'span','',files.length?(offset+1)+'–'+(offset+files.length)+' of '+res.total:'No results');
    btn(pages,'Next',()=>go(channel,q,offset+24)).disabled=offset+files.length>=res.total;
    tell('Select up to 24 files. Review detected titles and episode numbers before saving.');
    return true;
   }catch(e){tell(e.message,true);return false}finally{lock(false);sync()}
 }
 async function submit(action){
   const rows=selectedFiles();
   if(busy||!canRun(action,rows,dirty.size>0,overview.paused))return;
   if(action==='publish'&&!ask('Publish these '+rows.length+' drafts to viewers?\n\n'+rows.map(f=>models.get(f.message_id).title).join('\n')))return;
   if(action==='bunny'&&!ask('Queue '+rows.length+' uploads? Running the queue may incur Bunny charges.'))return;
   const server=host.value.trim().toLowerCase().replace(/^https:\/\//,'').replace(/\/$/,'');
   if(action==='verify'&&!/^mc-[a-z0-9]{6,24}\.bunny\.run$/.test(server)){tell('Enter the separate gateway hostname first.',true);host.focus();return}
   lock(true);log.replaceChildren();let n=0;
   try{
    if(action==='verify'){
     for(const [i,f] of rows.entries()){
      if(!alive())return;
      tell('Checking file '+(i+1)+' of '+rows.length+'…');
      try{
       const r=await verify({channel:channel.id,message:f.message_id,host:server});
       if(!r?.verified)throw Error('Verification incomplete');
       n++;selected.delete(f.message_id);
      }catch(e){add(log,'p','ci-warn','#'+f.message_id+' · '+e.message)}
     }
    }else{
     const items=rows.map(f=>payload(models.get(f.message_id)));
     const res=await run(action,{channel:channel.id,items});
     for(const item of res.items){
      if(item.ok){n++;selected.delete(Number(item.message));dirty.delete(Number(item.message))}
      else add(log,'p','ci-warn','#'+item.message+' · '+item.reason);
     }
    }
    if(!alive())return;
    if(await fetchRows(true))tell(n+' of '+rows.length+' '+({save:'drafts saved',verify:'files verified',bunny:'uploads queued',publish:'titles published'}[action])+'.',n!==rows.length);
    notice.scrollIntoView({block:'nearest'});
   }catch(e){tell(e.message,true)}finally{lock(false);sync()}
 }
 host.value=channel.host||'';await fetchRows();
}
