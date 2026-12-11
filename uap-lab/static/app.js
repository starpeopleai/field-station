'use strict';
const $=id=>document.getElementById(id),video=$('video'),canvas=$('canvas'),ctx=canvas.getContext('2d');
let state,current,frozen,bounds,start,token,busy=false,generation=0,captureTimer,mode=({label:'label',test:'test'}[new URLSearchParams(location.search).get('view')]||'live'),pendingDone=false,sessionFinished=false;
let activePointer=null,corner=null,frameRequest=null,reviewingId=null;
const timelineRequests=new Map();
const timelines=new Map();
let drafts=[];
let suggestions=[],activeSuggestion=null,suggestionNext=null;
function draftKey(){return "uap-targets:"+current.id}
function persistDrafts(){localStorage.setItem(draftKey(),JSON.stringify(drafts));renderTargets()}
function newId(){return [...crypto.getRandomValues(new Uint8Array(16))].map(v=>v.toString(16).padStart(2,"0")).join("")}
function renderTargets(){if(!current)return;const selected=$('trackObject').value;const tracks=[...new Set(drafts.map(t=>t.track_id||t.id))];$('trackObject').replaceChildren(option('new','New object'),...tracks.map((id,i)=>option(id,'Object '+(i+1))));if(tracks.includes(selected))$('trackObject').value=selected;$("targets").replaceChildren();for(const [i,target] of drafts.entries()){const row=document.createElement("div");row.className="target-chip";const jump=document.createElement("button");jump.textContent=`Object ${tracks.indexOf(target.track_id||target.id)+1} · ${target.time.toFixed(3)} s`;jump.onclick=()=>{resetSelection();video.pause();video.currentTime=target.time;scheduleCapture()};const remove=document.createElement("button");remove.textContent="×";remove.setAttribute("aria-label","Remove target "+(i+1));remove.onclick=()=>{drafts=drafts.filter(t=>t.id!==target.id);persistDrafts();draw()};const label=document.createElement("select");label.setAttribute("aria-label","Label for target "+(i+1));label.replaceChildren(...state.labels.map(v=>option(v,pretty(v))));label.value=target.label;label.onchange=()=>{for(const point of drafts)if((point.track_id||point.id)===(target.track_id||target.id))point.label=label.value;persistDrafts()};row.append(jump,label,remove);$("targets").append(row)}$("next").disabled=!drafts.length&&!current.annotations?.length;$("noTarget").disabled=!!drafts.length||!!current.annotations?.length;$("selectionHelp").textContent=drafts.length?`${drafts.length} target selection${drafts.length===1?"":"s"}. Draw another box to add a separate object. Use each box’s label dropdown. To follow an object in a later frame, choose its Object ID.`:"Drag a box, or tap two opposite corners. Scrub to label another moment, then Next.";}
function notice(text,error=false){if(window.stationNotifications&&/^Connection (to the station timed out|is slow)/.test(text)){window.stationNotifications.set('stationConnectionNotice','Connection is slow. Waiting for the station…',true);$('notice').textContent='';return;}$('notice').textContent=text;$('notice').classList.toggle('error',error)}
function pretty(s){if(s==='not_anomalous')return 'Not Anomalous';if(s==='cloud')return 'Cloud/Sky';if(s==='house')return 'Building/Structure';return s.replaceAll('_',' ').replace(/^./,x=>x.toUpperCase())}
function clock(s){return Math.floor(s/60)+':'+Math.floor(s%60).toString().padStart(2,'0')}
async function api(path,body,timeout=30000){const controller=new AbortController();const timer=setTimeout(()=>controller.abort(),timeout);try{const r=await fetch(path,{...(body===undefined&&path==='/api/live/rf'?{priority:'low'}:{}),...(body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Lab-Token':token},body:JSON.stringify(body)}),signal:controller.signal});const data=await r.json();if(!r.ok)throw Error(data.error||r.statusText);return data}catch(e){if(e.name==='AbortError')throw Error(window.FIELD_PUBLIC_READ_ONLY===true||body===undefined?'Connection to the station timed out. Please try again.':'Connection timed out. Your selections are kept; try again.');throw e}finally{clearTimeout(timer)}}

function option(value,label){const o=document.createElement('option');o.value=value;o.textContent=label;return o}
function link(text,url){const a=document.createElement('a');a.textContent=text;a.href=url;a.target='_blank';a.rel='noopener';return a}
function queue(){const source=$('labelSource').value;return (state?.videos||[]).filter(v=>!v.review?.completed&&!v.training_excluded).filter(v=>source==='all'||(source==='recorded'?['recorded-clip','model-detection','motion-collection'].includes(v.provenance?.collection):source==='imported'?!['recorded-clip','model-detection','motion-collection'].includes(v.provenance?.collection):v.provenance?.collection===source)).sort((a,b)=>a.created-b.created||a.id.localeCompare(b.id))}
function stopFrameRequest(){generation++;clearTimeout(captureTimer);frameRequest?.abort();frameRequest=null}
function releaseFrame(){frozen?.image.close?.();frozen=null}
function resetSelection(){stopFrameRequest();releaseFrame();bounds=null;start=null;corner=null;activePointer=null;canvas.hidden=!current;video.style.display='block';ctx.clearRect(0,0,canvas.width,canvas.height);$('next').disabled=!drafts.length&&!current?.annotations?.length}
function frameGeometry(){const w=video.videoWidth,h=video.videoHeight;if(!w||!h)return false;canvas.parentElement.style.aspectRatio=w+'/'+h;return true}
function freezeFrameNow(){if(!current||video.seeking)return false;const time=video.currentTime;if(frozen&&Math.abs(frozen.time-time)<.0001)return true;if(video.readyState<2||!frameGeometry())return false;const image=document.createElement('canvas');image.width=video.videoWidth;image.height=video.videoHeight;image.getContext('2d').drawImage(video,0,0);releaseFrame();frozen={image,time,native:false};canvas.width=image.width;canvas.height=image.height;canvas.hidden=false;video.style.display='block';draw();return true}
function loadVideo(id){resetSuggestions();resetSelection();current=state.videos.find(v=>v.id===id);if(!current)return;localStorage.setItem('uap-review-current',id);try{drafts=JSON.parse(localStorage.getItem(draftKey())||'[]')}catch{drafts=[]}renderTargets();video.preload='auto';video.src='/api/video?id='+id;video.load();$('frameStatus').hidden=false;$('retryVideo').hidden=true;$('empty').hidden=true;$('scrubber').max=current.duration;$('scrubber').value=0;$('clock').textContent='0:00 / '+clock(current.duration);$('videoTitle').textContent=current.name.replace(/\.mp4$/i,'');notice(current.preview_state==='preparing'?'Preparing this video for your browser…':'Scrub to the object, then draw a box around it.');updateScreens();capture()}
function updateScreens(){window.dispatchEvent(new CustomEvent('station-view',{detail:mode}));document.body.classList.toggle('live-mode',mode==='live');const q=queue();$('labelLibrary').hidden=mode!=='label';$('labelVideo').replaceChildren(...(q.length?q.map(v=>option(v.id,v.name)):[option('','No unreviewed videos in this queue')]));if(current&&q.some(v=>v.id===current.id))$('labelVideo').value=current.id;$('labelQueueStatus').textContent=q.length?'Choose any clip. Reviewed and omitted videos stay out of this queue.':'New recordings appear here after saving finishes.';$('labelTab').classList.toggle('active',mode==='label');$('testTab').classList.toggle('active',mode==='test');$('liveTab').classList.toggle('active',mode==='live');$('liveScreen').hidden=mode!=='live';$('labelScreen').hidden=mode!=='label'||!q.length||sessionFinished;$('doneScreen').hidden=mode!=='label'||(!!q.length&&!sessionFinished);$('testScreen').hidden=mode!=='test';$('queueProgress').textContent=q.length+' video'+(q.length===1?'':'s')+' to review';$('next').textContent=q.length===1?'Next':'Next';$('test').disabled=!state?.model||!state.videos.length;}
let refreshPending=false;
async function refresh(initial=false){
 if(mode==='live'){
  if(!initial && (token || window.FIELD_PUBLIC_READ_ONLY===true))return;
  if(window.FIELD_PUBLIC_READ_ONLY!==true)token=(await api('/api/labeled-frames/token')).token;
  updateScreens();fitLiveStage();pollLive();pollRF();
  return;
 }
 if(refreshPending)return;refreshPending=true;let incoming;try{const selectedVideo=initial&&mode==='label'&&window.FIELD_PUBLIC_READ_ONLY!==true&&new URLSearchParams(location.search).get('video');incoming=await api(selectedVideo?'/api/state?video='+encodeURIComponent(selectedVideo):'/api/state',undefined,!initial&&mode==='label'?180000:window.FIELD_PUBLIC_READ_ONLY===true?45000:30000)}finally{refreshPending=false;}if(activePointer!==null||corner)return;state=incoming;token=state.token;$('storage').textContent=(state.free_bytes/1024**3).toFixed(0)+' GiB free';const selected=$('videos').value;$('videos').replaceChildren(...state.videos.map(v=>option(v.id,v.name)));if(selected)$('videos').value=selected;if(initial){for(const label of state.labels){$('label').append(option(label,pretty(label)));$('testLabel').append(option(label,pretty(label)))}const requestedLabel=new URLSearchParams(location.search).get('label');if(state.labels.includes(requestedLabel)){$('label').value=requestedLabel;$('labelName').textContent=pretty(requestedLabel)}}
if(current){const old=current.preview_state;current=state.videos.find(v=>v.id===current.id);if(old==='preparing'&&current?.preview_state==='ready')video.src='/api/video?id='+current.id;}
if(mode==='label'&&(!current||current.review?.completed||current.training_excluded)){const q=queue();if(q.length){const remembered=new URLSearchParams(location.search).get('video')||localStorage.getItem('uap-review-current');loadVideo(q.some(v=>v.id===remembered)?remembered:q[0].id)}else{localStorage.removeItem('uap-review-current');resetSelection();current=null;video.pause();}}
const pub=state.publication||{};$('publishStatus').hidden=!pub.enabled;$('publishStatus').replaceChildren();if(pub.enabled){const text=pub.phase==='failed'?'GitHub upload failed; retry is queued.':pub.phase==='preparing'?'Preparing the model upload…':pub.phase==='uploading'?'Uploading model to GitHub…':pub.pending?'Model upload queued.':pub.phase==='published'?'Model uploaded to GitHub.':'Automatic model uploads enabled.';$('publishStatus').append(document.createTextNode(text));if(pub.url){$('publishStatus').append(document.createTextNode(' '),link('View version',pub.url))}}
$('model').textContent=state.model?`Saved model ${state.model.id.slice(0,8)} · ${state.model.examples.length} labeled targets`:'Finish labeling and choose Done to save your model.';updateScreens();renderRuns();if(mode==='live'){fitLiveStage();pollLive();pollRF()}}
function scheduleCapture(){if(mode!=='label'||!current||!video.paused||!video.readyState||activePointer!==null||corner)return;freezeFrameNow();clearTimeout(captureTimer);captureTimer=setTimeout(capture,100)}
async function capture(){if(!current||!video.paused||video.seeking||activePointer!==null||corner)return;freezeFrameNow();if(frozen?.native)return;frameRequest?.abort();const controller=new AbortController();frameRequest=controller;const id=current.id,time=video.currentTime,gen=++generation;try{const r=await fetch(`/api/frame?id=${id}&time=${Math.min(time,current.duration-.0001)}`,{signal:controller.signal});if(!r.ok)throw Error((await r.json()).error);const image=await createImageBitmap(await r.blob());if(gen!==generation||current?.id!==id||!video.paused||activePointer!==null||corner){image.close();return}releaseFrame();frozen={image,time,native:true};canvas.parentElement.style.aspectRatio=image.width+'/'+image.height;$('frameStatus').hidden=true;canvas.width=image.width;canvas.height=image.height;canvas.hidden=false;video.style.display='block';draw()}catch(e){if(e.name!=='AbortError'&&gen===generation&&!frozen)notice(e.message,true)}finally{if(frameRequest===controller)frameRequest=null}}
video.onloadedmetadata=()=>{frameGeometry();scheduleCapture()};video.onloadeddata=()=>{$('frameStatus').hidden=true;scheduleCapture()};video.onseeked=()=>{$('frameStatus').hidden=true;canvas.classList.remove('loading');scheduleCapture()};video.onseeking=()=>{$('frameStatus').hidden=false;canvas.classList.add('loading')};video.onpause=()=>{$('play').textContent='Play';scheduleCapture()};video.onplay=()=>{$('play').textContent='Pause';stopFrameRequest();releaseFrame();bounds=null;corner=null;frameGeometry();canvas.hidden=false;ctx.clearRect(0,0,canvas.width,canvas.height)};
video.ontimeupdate=()=>{$('scrubber').value=video.currentTime;$('clock').textContent=clock(video.currentTime)+' / '+clock(current?.duration||0)};
$('scrubber').oninput=()=>{const time=Number($('scrubber').value);video.pause();resetSelection();video.currentTime=time;$('clock').textContent=clock(time)+' / '+clock(current.duration);scheduleCapture()};
video.onerror=()=>{$('frameStatus').hidden=true;$('retryVideo').hidden=false;notice('Video playback could not load. Tap Retry video. Your selections are kept.',true)};
$('retryVideo').onclick=()=>{if(current)loadVideo(current.id)};
$('play').onclick=()=>{if(video.paused){resetSelection();video.play().catch(e=>notice(e.message,true))}else video.pause()};
async function step(direction){if(!current)return;video.pause();resetSelection();const id=current.id;try{let times=timelines.get(id);if(!times){let pending=timelineRequests.get(id);if(!pending){pending=api('/api/timeline?id='+id,undefined,120000).then(values=>{timelines.set(id,values);return values}).finally(()=>timelineRequests.delete(id));timelineRequests.set(id,pending)}times=await pending}if(current?.id!==id)return;const t=video.currentTime,next=direction>0?times.find(v=>v>t+.00001):times.findLast(v=>v<t-.00001);if(next!==undefined)video.currentTime=next;else scheduleCapture()}catch(e){notice(e.message,true)}}
$('labelSource').onchange=()=>{sessionFinished=false;const q=queue();if(q.length)loadVideo(q[0].id);else{current=null;resetSelection();video.pause();updateScreens()}};$('labelVideo').onchange=()=>{if($('labelVideo').value){sessionFinished=false;loadVideo($('labelVideo').value)}};
$('back').onclick=()=>step(-1);$('forward').onclick=()=>step(1);
function point(e){const r=canvas.getBoundingClientRect();return{x:Math.max(0,Math.min(1,(e.clientX-r.left)/r.width)),y:Math.max(0,Math.min(1,(e.clientY-r.top)/r.height))}}
function draw(){if(!frozen)return;ctx.drawImage(frozen.image,0,0);const boxes=drafts.filter(t=>Math.abs(t.time-frozen.time)<.001).map(t=>({bounds:t.bounds,index:[...new Set(drafts.map(p=>p.track_id||p.id))].indexOf(t.track_id||t.id)+1}));if(activeSuggestion&&frozen.native&&Math.abs(activeSuggestion.time-frozen.time)<.001)boxes.push({bounds:activeSuggestion.bounds,index:'Suggestion'});if(bounds)boxes.push({bounds,index:null});$('useSuggestion').disabled=!(activeSuggestion&&frozen.native&&Math.abs(activeSuggestion.time-frozen.time)<.001&&$('suggestionLabel').value);ctx.strokeStyle='#91ffda';ctx.lineWidth=Math.max(2,canvas.width/500);ctx.font=`${Math.max(16,canvas.width/65)}px "IBM Plex Mono", monospace`;ctx.fillStyle='#91ffda';for(const item of boxes){const{x,y,w,h}=item.bounds;ctx.strokeRect(x*canvas.width,y*canvas.height,w*canvas.width,h*canvas.height);if(item.index)ctx.fillText(String(item.index),x*canvas.width+4,Math.max(20,y*canvas.height-6))}if(corner){const x=corner.x*canvas.width,y=corner.y*canvas.height,r=canvas.width/80;ctx.beginPath();ctx.moveTo(x-r,y);ctx.lineTo(x+r,y);ctx.moveTo(x,y-r);ctx.lineTo(x,y+r);ctx.stroke()}}
function rectangle(a,b){return{x:Math.min(a.x,b.x),y:Math.min(a.y,b.y),w:Math.abs(b.x-a.x),h:Math.abs(b.y-a.y)}}
function commitBox(box){if(box.w*canvas.width<3||box.h*canvas.height<3)return false;const track=$('trackObject').value==='new'?newId():$('trackObject').value;const prior=drafts.find(t=>(t.track_id||t.id)===track);if(drafts.some(t=>(t.track_id||t.id)===track&&Math.abs(t.time-frozen.time)<.00001)){notice('This object already has a box on this frame. Remove it to redraw.',true);return false}drafts.push({id:newId(),track_id:track,time:frozen.time,bounds:box,label:prior?.label||$('label').value});persistDrafts();$('trackObject').value='new';return true}
canvas.onpointerdown=e=>{if(busy||activePointer!==null||e.isPrimary===false||(e.pointerType==='mouse'&&e.button!==0))return;e.preventDefault();if(!freezeFrameNow())return;stopFrameRequest();activePointer=e.pointerId;start=point(e);bounds=null;video.pause();try{canvas.setPointerCapture(e.pointerId)}catch{}draw()};
function movePointer(e){if(e.pointerId!==activePointer||!start)return;e.preventDefault();bounds=rectangle(start,point(e));draw()}
function endPointer(e,cancelled=false){if(e.pointerId!==activePointer)return;e.preventDefault();const origin=start;const end=point(e);activePointer=null;start=null;bounds=null;try{if(canvas.hasPointerCapture(e.pointerId))canvas.releasePointerCapture(e.pointerId)}catch{}if(cancelled){corner=null;draw();return}const rect=canvas.getBoundingClientRect();const distance=Math.hypot((end.x-origin.x)*rect.width,(end.y-origin.y)*rect.height);if(distance<=5){if(corner){const box=rectangle(corner,end);if(commitBox(box))corner=null}else corner=end}else{corner=null;commitBox(rectangle(origin,end))}draw();$('next').disabled=!!corner||(!drafts.length&&!current?.annotations?.length);if(corner)$('selectionHelp').textContent='Tap the opposite corner to finish the box.'}
window.addEventListener('pointermove',movePointer,{passive:false});window.addEventListener('pointerup',e=>endPointer(e),{passive:false});window.addEventListener('pointercancel',e=>endPointer(e,true),{passive:false});
window.addEventListener('blur',()=>{activePointer=null;start=null;bounds=null;corner=null;draw()});
canvas.addEventListener('contextmenu',e=>e.preventDefault());
$('label').onchange=()=>{$('labelName').textContent=pretty($('label').value);$('labelOptions').open=false;};
function advanceReview(){const q=queue();if(q.length)loadVideo(q[0].id);else{resetSelection();current=null;video.pause();localStorage.removeItem('uap-review-current');updateScreens()}}
async function review(noTarget=false){if(corner&&!noTarget){notice('Tap the opposite corner to finish your box.');return false}if(busy||!current||(!noTarget&&!drafts.length&&!current.annotations?.length))return;const id=current.id,sha=current.sha256,key=draftKey(),total=noTarget?0:drafts.length;stopFrameRequest();activePointer=null;start=null;busy=true;reviewingId=id;$('next').disabled=true;$('noTarget').disabled=true;$('omit').disabled=true;$('finish').disabled=true;$('next').textContent=total?'Saving 0/'+total+'…':'Saving…';notice(total?'Saving '+total+' target selections…':'Saving review…');let polling=false;
const timer=setInterval(async()=>{if(polling||reviewingId!==id)return;polling=true;try{const p=await api('/api/review-progress?id='+id,undefined,5000);if(reviewingId===id&&current?.id===id&&p.state==='saving'){$('next').textContent='Saving '+p.completed+'/'+p.total+'…';notice('Saving target '+p.completed+' of '+p.total+'…')}}catch{}finally{polling=false}},750);
try{const result=await api('/api/review',{id,targets:noTarget?[]:drafts,no_target:noTarget},180000);const {annotations,...reviewState}=result;for(const v of state.videos){if(v.id===id||(sha&&v.sha256===sha))v.review=reviewState;if(v.id===id){const merged=[...(v.annotations||[]),...drafts];v.annotations=annotations||merged.filter((a,i)=>merged.findIndex(b=>b.id===a.id)===i);}}localStorage.removeItem(key);drafts=[];pendingDone=true;notice('Saved. Loading the next video…');advanceReview();if(!queue().length)notice('All reviewed. Choose Done to save your model.');return true}catch(e){notice(e.message,true);if(current)renderTargets();return false}finally{clearInterval(timer);reviewingId=null;busy=false;$('next').textContent='Next';$('omit').disabled=false;$('finish').disabled=false;if(current)renderTargets()}}
$('omit').onclick=async()=>{if(busy||!current)return;busy=true;$('omit').disabled=true;try{const key=draftKey();await api('/api/omit',{id:current.id});localStorage.removeItem(key);drafts=[];await refresh();notice('Video omitted from training. Your original is still saved.')}catch(e){notice(e.message,true)}finally{busy=false;$('omit').disabled=false}};
$('next').onclick=()=>review();$('noTarget').onclick=()=>review(true);
$('done').onclick=async()=>{if(busy)return;busy=true;$('done').disabled=true;try{const hasExamples=state.videos.some(v=>!v.training_excluded&&v.annotations?.length);if(hasExamples){await api('/api/train',{});await refresh();$('doneTitle').textContent='Model saved';$('doneMessage').textContent='Your model is saved on the SSD and ready for video processing.';notice('Done. Your model is saved.')}else{notice('Done. Reviews saved. Select at least one target to create a model.');$('doneMessage').textContent='Your reviews are saved.'}$('done').hidden=true;pendingDone=false;sessionFinished=true;updateScreens()}catch(e){notice(e.message,true)}finally{busy=false;$('done').disabled=false}};
$('finish').onclick=async()=>{if(busy)return;if(corner){notice('Tap the opposite corner to finish your box.');return}if(drafts.length||current?.annotations?.length){const saved=await review();if(!saved)return}if(busy)return;await $('done').onclick()};
$('labelTab').onclick=()=>{location.href='/label-videos'};$('liveTab').onclick=()=>{closePanels();mode='live';video.pause();updateScreens();notice('Motion candidates preserve provisional footage; saved-model classification is queued.');pollLive()};
$('testTab').onclick=()=>{location.href='/models'};
$('test').onclick=async()=>{try{await api('/api/test',{id:$('videos').value,threshold:Number($('threshold').value),labels:[$('testLabel').value]});await refresh();notice('Processing started. Results appear below.')}catch(e){notice(e.message,true)}};
$('upload').onchange=()=>{const file=$('upload').files[0];if(!file||busy)return;busy=true;const xhr=new XMLHttpRequest();xhr.open('POST','/api/upload?name='+encodeURIComponent(file.name));xhr.setRequestHeader('X-Lab-Token',token);$('uploadProgress').hidden=false;notice('Uploading '+file.name+'…');xhr.upload.onprogress=e=>{if(e.lengthComputable)$('uploadProgress').value=e.loaded/e.total*100};xhr.onload=async()=>{busy=false;$('uploadProgress').hidden=true;try{const result=JSON.parse(xhr.responseText);if(xhr.status!==200)throw Error(result.error);await refresh();notice(result.duplicate?(result.review?.completed?'Already reviewed. This copy will stay out of the queue.':result.training_excluded?'Already omitted. This copy will stay out of the queue.':'This video is already in the queue.'):'Video added to the queue.')}catch(e){notice(e.message,true)}};xhr.onerror=()=>{busy=false;$('uploadProgress').hidden=true;notice('Upload interrupted. Select the file to retry.',true)};xhr.send(file);$('upload').value=''};
const runNodes=new Map();
function renderRuns(){if(!state.runs.length)return;for(const run of state.runs){const signature=JSON.stringify(run);let entry=runNodes.get(run.id);if(entry?.signature===signature)continue;const panel=document.createElement('div');panel.className='run';const title=document.createElement('h3');title.textContent=(state.videos.find(v=>v.id===run.video_id)?.name||'Video')+' · '+pretty(run.state);const info=document.createElement('p');info.className='muted';info.textContent=run.error||run.message||'Queued';panel.append(title,info);if(run.frame_count){const p=document.createElement('p');p.textContent=`${run.processed_frames||run.frame_count} / ${run.frame_count} frames · ${run.detected_frames??'…'} matched`;panel.append(p)}const base='/results/'+run.id+'/';const links=document.createElement('div');links.className='links';links.append(link('Run manifest',base+'run.json'));if(run.frame_count)links.append(link('Native frames',base+'frames/'),link('Source timestamps',base+'timestamps.json'),link('Frame detections',base+'detections.jsonl'));panel.append(links);for(const [i,event] of (run.segments||[]).entries()){const d=document.createElement('details');const s=document.createElement('summary');s.textContent=`Sequence ${i+1} · frames ${event.first_saved}–${event.last_saved} · ${event.start_seconds.toFixed(3)} s`;d.append(s);const v=document.createElement('video');v.controls=true;v.playsInline=true;v.preload='none';v.src=base+event.full_size;d.append(v);const row=document.createElement('div');row.className='links';row.append(link('Full-size clip',base+event.full_size),link('Saved event frames',base+event.frames+'/'));d.append(row);for(const c of event.crops){const crop=document.createElement('div');crop.className='clip';const text=document.createElement('p');text.textContent=pretty(c.label)+' · Target '+(c.target_id||Number(c.file.match(/target-(\d+)/)?.[1]||1));const player=document.createElement('video');player.controls=true;player.playsInline=true;player.preload='none';player.src=base+c.file;crop.append(text,player,link('Download cropped clip',base+c.file));d.append(crop)}panel.append(d)}if(entry)entry.node.replaceWith(panel);else if(runNodes.size===0)$('runs').replaceChildren(panel);else {const next=[...$('runs').children].find(n=>Number(n.dataset.created)<run.created);if(next)$('runs').insertBefore(panel,next);else $('runs').append(panel);}panel.dataset.created=run.created;runNodes.set(run.id,{signature,node:panel})}}
Promise.resolve().then(()=>refresh(true)).then(()=>{if(mode==='label'&&new URLSearchParams(location.search).has('video')&&window.FIELD_PUBLIC_READ_ONLY!==true)return refresh()}).catch(e=>notice(e.message,true));setInterval(()=>{if(!document.hidden&&!busy&&activePointer===null&&!corner)refresh().catch(()=>{})},mode==='label'?60000:4000);

let liveState,sessionState,livePolling=false,liveImageLoading=false,sessionBusy=false,liveFrameReceivedAt=null,lastRenderedFrameEpoch=null,sessionReceivedAt=null;
// Allow two missed polls, but require a fresh session identity before recording writes.
const sessionGraceMs=15000, sessionOpenedAt=performance.now();
function recentSession(maxAge=sessionGraceMs){
 return sessionReceivedAt!==null&&performance.now()-sessionReceivedAt<maxAge;
}
function cameraReadyForRecording(){return !sessionState?.recording_paused&&liveState?.camera_no_signal===false&&!liveState?.preview_error&&liveFrameReceivedAt!==null&&performance.now()-liveFrameReceivedAt<5000}
function updateLiveHealth(error=null){
 const analysis=liveState?.native_analysis;
 if(analysis){
  const analysisError=analysis.error||analysis.capture_error||(Date.now()/1000-(analysis.analyzed_epoch||0)>5?'Analysis status is delayed':null);
  $('nativeAnalysisStatus').textContent=`Capture: ${Number(analysis.capture?.measured_fps||0).toFixed(2)} fps · ${analysis.capture?.captured_frames||0} delivered · ${analysis.capture?.inferred_missing_frames||0} inferred missing. Analysis this capture: ${analysis.generation_analyzed_frames||0} frames · ${analysis.generation_missing_frames||0} missing · ${Number(analysis.latency_seconds||0).toFixed(2)} s post-delivery latency · ${analysis.backlog_frames||0} pending · ${analysis.journal_queue_frames||0} journal records pending. Historical analysis gaps: ${analysis.missing_frames||0}. Operational check: ${liveState.qualification?.state||'starting'} (${Math.floor((liveState.qualification?.clean_seconds||0)/60)} clean minutes of 24 hours). Model classification is a separate queued stage.`;if(analysisError)$('nativeAnalysisStatus').textContent+=' Error: '+analysisError;
 }
 // Camera health follows successfully displayed, advancing frames—not inference or recording-status requests.
 const connected=liveFrameReceivedAt!==null&&performance.now()-liveFrameReceivedAt<5000;
 const noSignal=!!liveState?.camera_no_signal;
 // Keep the last image through a brief reconnect, explicitly marked below.
 // A confirmed HDMI no-signal or a sustained outage still gets the test card.
 const showStandby=noSignal||liveFrameReceivedAt===null||performance.now()-liveFrameReceivedAt>=20000;
 $('noSignalCard').hidden=!showStandby;
 $('liveViewer').classList.toggle('no-camera-signal',showStandby);
 const sessionFresh=recentSession();
 if(!sessionFresh&&performance.now()-sessionOpenedAt>=sessionGraceMs)$('sessionStatus').textContent='Recording status unavailable';
 const manualActive=!!sessionState?.active&&sessionState.active.capture_origin!=='provisional_motion';
 $('liveViewer').classList.toggle('manual-start-unavailable',!cameraReadyForRecording());
 $('liveViewer').classList.toggle('manual-recording-active',manualActive);
 $('sessionToggle').disabled=window.FIELD_PUBLIC_READ_ONLY===true||sessionBusy||!sessionFresh||(!manualActive&&!cameraReadyForRecording());
 $('sessionLabel').textContent=manualActive&&!cameraReadyForRecording()?'Stop recording':'Manual Recording';
 const node=$('liveStatus'),reason=error||liveState?.preview_error||sessionState?.camera_error;
 const recording=!!sessionState?.active&&sessionState.active.state==='recording'&&sessionFresh;
 if(noSignal){node.dataset.state='no-signal';node.querySelector('span:last-child').textContent='No signal';node.title='Cam Link is connected; waiting for the camera HDMI signal';node.setAttribute('aria-label','No camera signal');return}
 node.dataset.state=connected?(recording?'recording':'live'):'connecting';
 node.querySelector('span:last-child').textContent=connected?(sessionState?.recording_paused|| (recording?'Recording':'Live')):sessionState?.camera_error?.includes('storage reserve')?'Reclaiming storage…':'Reconnecting…';
 node.title=connected?(recording?'Video is being recorded':'Camera frames are updating'):reason||'Waiting for fresh camera frames';
 node.setAttribute('aria-label',connected?(recording?'Recording video':'Live feed connected'):'Live feed reconnecting');
}
function paintLiveTags(){const image=$('liveImage'),overlay=$('liveBoxes');if(!image.naturalWidth)return;overlay.width=image.naturalWidth;overlay.height=image.naturalHeight;const ctx=overlay.getContext('2d');ctx.clearRect(0,0,overlay.width,overlay.height);if(!liveState)return;ctx.lineWidth=Math.max(2,overlay.width/640);ctx.font=Math.max(16,Math.round(overlay.width/70))+'px "IBM Plex Mono", monospace';const groups=[];if(liveState.display_epoch&&Math.abs(Number(lastRenderedFrameEpoch)-liveState.display_epoch)<.5)groups.push({objects:liveState.display_tags||[],width:1920,height:1080,motion:false});if(Date.now()/1000-(liveState.inference_epoch||0)<3)groups.push({objects:liveState.objects||[],width:liveState.width,height:liveState.height,motion:false});for(const group of groups){const sx=overlay.width/(group.width||overlay.width),sy=overlay.height/(group.height||overlay.height);for(const object of group.objects){if(object.label!=='anomalous'||object.source==='display_only')continue;const [x,y,w,h]=object.box;const color=group.motion?'#b5d5ff':object.confirmed?'#91ffda':'#ffcf33';ctx.strokeStyle=color;ctx.fillStyle=color;ctx.setLineDash(group.motion?[3,5]:object.confirmed?[]:[8,4]);ctx.strokeRect(x*sx,y*sy,w*sx,h*sy);ctx.setLineDash([]);const text=group.motion?'Motion · M'+object.motion_id:(object.target_id?'T'+object.target_id+' · ':'')+pretty(object.label)+' · Model';const tx=Math.max(0,Math.min(x*sx,overlay.width-ctx.measureText(text).width-8));const ty=Math.max(22,y*sy-6);ctx.fillStyle='#071013dc';ctx.fillRect(tx,ty-22,ctx.measureText(text).width+8,27);ctx.fillStyle=color;ctx.fillText(text,tx+4,ty)}}}
let liveObjectURL=null;
async function loadLiveFrame(stamp){
 if(liveImageLoading)return;
 liveImageLoading=true;
 const controller=new AbortController();let objectURL=null;
 const timer=setTimeout(()=>controller.abort(),window.FIELD_PUBLIC_READ_ONLY===true?45000:3000);
 try{
  const response=await fetch('/api/live/frame?t='+stamp+'&after='+encodeURIComponent(lastRenderedFrameEpoch||''),{signal:controller.signal,cache:'no-store'});
  if(response.status===204)return;
  if(!response.ok)throw Error('Camera frame unavailable');
  const blob=await response.blob();objectURL=URL.createObjectURL(blob);
  const decode=window.createImageBitmap?createImageBitmap(blob).then(bitmap=>bitmap.close()):(()=>{const image=new Image();image.src=objectURL;return image.decode();})();
  await Promise.race([decode,new Promise((_,reject)=>{
   if(controller.signal.aborted)reject(Error('Camera frame timed out'));
   else controller.signal.addEventListener('abort',()=>reject(Error('Camera frame timed out')),{once:true});
  })]);
  if(controller.signal.aborted)return;
  const old=liveObjectURL;liveObjectURL=objectURL;objectURL=null;
  $('liveImage').src=liveObjectURL;
  stamp=response.headers.get('X-Frame-Epoch')||stamp;
  if(String(stamp)!==lastRenderedFrameEpoch){lastRenderedFrameEpoch=String(stamp);liveFrameReceivedAt=performance.now()}
  if(old)URL.revokeObjectURL(old);
  paintLiveTags();updateLiveHealth();
 }catch(e){updateLiveHealth(e.message)}finally{
  clearTimeout(timer);if(objectURL)URL.revokeObjectURL(objectURL);liveImageLoading=false;
 }
}
$('liveImage').onload=()=>{fitLiveStage();paintLiveTags();updateLiveHealth()};

async function pollLive(){
 if(document.hidden||mode!=='live'||livePolling)return;livePolling=true;
 try{
  const response=await (window.stationTelemetry?.read('/api/live/status') ?? api('/api/live/status',undefined,window.FIELD_PUBLIC_READ_ONLY===true?45000:2500));liveState=response;
  if(window.FIELD_PUBLIC_READ_ONLY===true&&!liveState.camera_no_signal&&!liveImageLoading&&liveState.frame_epoch&&String(liveState.frame_epoch)!==lastRenderedFrameEpoch&&!liveState.preview_error){void loadLiveFrame(liveState.frame_epoch)}
  paintLiveTags();updateLiveHealth();
 }catch(e){updateLiveHealth(e.message)}finally{livePolling=false}
}
let sessionRequest=null;
function pollSession(forAction=false){
 if(document.hidden||mode!=='live'||(sessionBusy&&!forAction))return Promise.resolve(false);
 if(sessionRequest)return sessionRequest;
 sessionRequest=(async()=>{
  try{
   const state=await (window.stationTelemetry?.read('/api/live/session')??api('/api/live/session',undefined,window.FIELD_PUBLIC_READ_ONLY===true?45000:8000));
   if(!state||!Object.hasOwn(state,'active'))return false;
   sessionState=state;sessionReceivedAt=performance.now();
   const active=state.active;
   $('sessionToggle').checked=!!active&&active.capture_origin!=='provisional_motion';
   $('sessionStatus').textContent=active?(active.capture_origin==='provisional_motion'?'Provisional capture · ':'Recording · ')+active.id+' · '+(active.rf_records||0)+' RF snapshots':'';
   return true;
  }catch{return false;}
 })().finally(()=>{sessionRequest=null;updateLiveHealth();});
 return sessionRequest;
}
setInterval(pollSession,1000);setInterval(()=>{if(mode==='live')updateLiveHealth()},1000);pollSession();


async function manualSession(action){
 if(sessionBusy||window.FIELD_PUBLIC_READ_ONLY===true)return;
 const expectedId=sessionState?.active?.id;
 sessionBusy=true;updateLiveHealth();
 try{
  if((sessionRequest||!recentSession(5000))&&!await pollSession(true)){
   notice('Could not confirm recording status. Try again.',true);return;
  }
  const active=sessionState?.active;
  if(active?.id!==expectedId)return;
  if(action==='start'&&!cameraReadyForRecording())return;
  if(action==='stop'&&(!active?.id||active.capture_origin==='provisional_motion'))return;
  await api('/api/live/'+action,action==='stop'?{session_id:expectedId}:{});
  notice(action==='start'?'Manual session recording. Video and RF logs are being saved.':'Session stopped. Automatic model-triggered capture remains armed.');
 }catch(error){notice(error.message,true);}
 finally{
  await pollSession(true);sessionBusy=false;
  $('sessionToggle').checked=!!sessionState?.active&&sessionState.active.capture_origin!=='provisional_motion';
  updateLiveHealth();
 }
}
$('sessionToggle').onchange=()=>manualSession($('sessionToggle').checked?'start':'stop');
setInterval(pollLive,window.FIELD_PUBLIC_READ_ONLY===true?250:1000);
// Preview requests run independently of status, inference and recording I/O.
// Keep a camera connection open while telemetry uses the other browser sockets.
let streamController, retryStreamAt=0;
async function streamCamera(){
 const controller=new AbortController();
 streamController=controller;
 let timer;
 function deadline(){clearTimeout(timer);timer=setTimeout(()=>controller.abort(),4000)}
 try{
  deadline();
  const response=await fetch('/api/live/stream',{signal:controller.signal,cache:'no-store',priority:'high'});
  if(!response.ok||!response.headers.get('Content-Type')?.includes('multipart/x-mixed-replace'))return;
  const reader=response.body.getReader(),decoder=new TextDecoder();
  let buffer=new Uint8Array(),length=0,epoch='';
  while(!document.hidden&&mode==='live'){
   const {value,done}=await reader.read();
   if(done)break;
   if(buffer.length){const both=new Uint8Array(buffer.length+value.length);both.set(buffer);both.set(value,buffer.length);buffer=both}
   else buffer=value;
   let latest;
   while(buffer.length){
    if(!length){
     let end=-1;
     for(let i=0;i+3<buffer.length;i++)if(buffer[i]===13&&buffer[i+1]===10&&buffer[i+2]===13&&buffer[i+3]===10){end=i;break}
     if(end<0){if(buffer.length>512)throw Error('Invalid frame header');break}
     const header=decoder.decode(buffer.subarray(0,end));
     length=Number(/Content-Length: (\d+)/i.exec(header)?.[1]);
     epoch=/X-Frame-Epoch: ([\d.]+)/i.exec(header)?.[1];
     if(!length||length>16*1024*1024||!epoch)throw Error('Invalid frame header');
     buffer=buffer.subarray(end+4);
    }
    if(buffer.length<length+2)break;
    latest={image:new Blob([buffer.subarray(0,length)],{type:'image/jpeg'}),epoch};
    buffer=buffer.subarray(length+2);length=0;
   }
   if(latest){
    deadline();
    const old=liveObjectURL;
    liveObjectURL=URL.createObjectURL(latest.image);
    $('liveImage').src=liveObjectURL;
    lastRenderedFrameEpoch=latest.epoch;liveFrameReceivedAt=performance.now();
    if(old)URL.revokeObjectURL(old);
    updateLiveHealth();
   }
  }
 }catch{updateLiveHealth()}finally{clearTimeout(timer);controller.abort();streamController=null}
}
document.addEventListener('visibilitychange',()=>{if(document.hidden)streamController?.abort()});
async function cameraFrames(){
 const started=performance.now();
 if(window.FIELD_PUBLIC_READ_ONLY!==true&&mode==='live'&&!document.hidden){
  if(performance.now()>=retryStreamAt){await streamCamera();retryStreamAt=performance.now()+5000;}
  if(!document.hidden&&mode==='live')await loadLiveFrame(Date.now());
 }
 setTimeout(cameraFrames,Math.max(0,1000/60-(performance.now()-started)));
}
if(window.FIELD_PUBLIC_READ_ONLY!==true)void cameraFrames();

const liveViewer=$('liveViewer'),liveStage=$('liveStage');
function fitLiveStage(){const r=liveViewer.getBoundingClientRect(),image=$('liveImage'),ratio=image.naturalWidth&&image.naturalHeight?image.naturalWidth/image.naturalHeight:16/9;if(!r.width||!r.height)return;const width=Math.max(r.width,r.height*ratio);liveStage.style.width=width+'px';liveStage.style.height=(width/ratio)+'px'}
new ResizeObserver(fitLiveStage).observe(liveViewer);window.addEventListener('resize',fitLiveStage);
function closePanels(){for(const [button,panel] of [['menuToggle','mainNav'],['infoToggle','infoPanel']]){$(panel).hidden=true;$(button).setAttribute('aria-expanded','false')}}
for(const [button,panel] of [['menuToggle','mainNav'],['infoToggle','infoPanel']]){$(button).onclick=()=>{const opening=$(panel).hidden;closePanels();$(panel).hidden=!opening;$(button).setAttribute('aria-expanded',String(opening));if(opening&&panel==='mainNav')$('liveTab').focus()};}
document.addEventListener('keydown',e=>{if(e.key==='Escape'){const button=!$('infoPanel').hidden?'infoToggle':!$('mainNav').hidden?'menuToggle':null;closePanels();if(button)$(button).focus()}});
document.addEventListener('pointerdown',e=>{if(!e.target.closest('.app-controls'))closePanels()});
let chromeTimer;
function showLiveChrome(){document.body.classList.remove('chrome-idle');clearTimeout(chromeTimer);if(document.body.dataset.cameraFade==='off')return;chromeTimer=setTimeout(()=>{if(mode==='live'&&$('mainNav').hidden&&$('infoPanel').hidden&&!document.activeElement?.closest('.app-controls,.session-control'))document.body.classList.add('chrome-idle')},5000)}
window.addEventListener('camera-fade-change',showLiveChrome);
for(const event of ['pointermove','pointerdown','touchstart','focusin'])document.addEventListener(event,showLiveChrome,{passive:true});
showLiveChrome();

let rfPolling=false,rfLocalHour=null;
let rfBright=false,rfSampleTime=0,rfSampleCanvas=null;
let rfLast={},rfServerEpoch=null,rfServerReceived=0;
function rfNow(){return rfServerEpoch===null?Date.now()/1000:rfServerEpoch+(performance.now()-rfServerReceived)/1000}
function renderRF(disconnected=false){const a=paintRF('rfNarrow',rfLast.narrow),b=paintRF('rfWide',rfLast.wide);$('rfStatus').textContent=disconnected?'Connection interrupted · retrying':a&&b?'Both receivers live':a||b?'One receiver reconnecting':'Waiting for receivers';drawExpandedWaterfall()}
function rfPalette(){
 if(!$('noSignalCard').hidden)return {ink:'#9bc98c'};
 // Sample only the camera pixels behind the overlay, never the graph itself.
 if(Date.now()-rfSampleTime>500){rfSampleTime=Date.now();try{
  const image=$('liveImage'),area=$('rfOverlay').getBoundingClientRect(),frame=image.getBoundingClientRect();
  if(!image.naturalWidth||!frame.width||!frame.height)throw Error('Camera unavailable');
  const left=Math.max(area.left,frame.left),top=Math.max(area.top,frame.top),right=Math.min(area.right,frame.right),bottom=Math.min(area.bottom,frame.bottom);
  if(right<=left||bottom<=top)throw Error('No camera overlap');
  rfSampleCanvas=rfSampleCanvas||document.createElement('canvas');rfSampleCanvas.width=32;rfSampleCanvas.height=16;
  const sample=rfSampleCanvas.getContext('2d',{willReadFrequently:true});
  sample.drawImage(image,(left-frame.left)*image.naturalWidth/frame.width,(top-frame.top)*image.naturalHeight/frame.height,(right-left)*image.naturalWidth/frame.width,(bottom-top)*image.naturalHeight/frame.height,0,0,32,16);
  const pixels=sample.getImageData(0,0,32,16).data;let light=0;
  for(let i=0;i<pixels.length;i+=4)light+=(.2126*pixels[i]+.7152*pixels[i+1]+.0722*pixels[i+2])/255;
  light/=pixels.length/4;
  // Hysteresis avoids flicker as clouds or foliage move behind the graph.
  if(light>.65)rfBright=true;else if(light<.45)rfBright=false;
 }catch{/* Keep the last measured contrast until another frame is available. */}}
 return rfBright?{ink:'#111111'}:{ink:'#ffffff'};
}
function paintRFContext(ctx,range,plotWidth,plotHeight,ink){
 const low=1525000000,high=1660000000,span=range[1]-range[0];
 if(span<=0||low<range[0]||high>range[1])return;
 const left=(low-range[0])/span*plotWidth,right=(high-range[0])/span*plotWidth,center=(left+right)/2;
 ctx.save();
 // Preserve the true narrow-receiver width; a labeled callout makes the small band visible.
 ctx.fillStyle=ink;ctx.globalAlpha=ink==='#111111'?.18:.3;ctx.fillRect(left,35,right-left,plotHeight);ctx.globalAlpha=1;
 ctx.strokeStyle=ink;ctx.lineWidth=1;
 ctx.strokeRect(left,35,right-left,plotHeight);
 const label='1525–1660 MHz',labelX=Math.max(0,Math.min(center+16,plotWidth-140));
 ctx.font='18px "IBM Plex Mono", monospace';ctx.fillStyle=ctx.strokeStyle;
 ctx.beginPath();ctx.moveTo(center,35);ctx.lineTo(center,27);ctx.lineTo(labelX-4,17);ctx.stroke();
 ctx.fillText(label,labelX,22);
 ctx.restore();
}
const rfDisplayScales=new Map();
function rfDisplayScale(id,values,now,fresh=true){
 let minimum=Infinity,maximum=-Infinity;
 for(const value of values)if(typeof value==='number'&&Number.isFinite(value)){minimum=Math.min(minimum,value);maximum=Math.max(maximum,value);}
 const previous=rfDisplayScales.get(id);
 if(!Number.isFinite(minimum))return previous||{low:-100,high:-40};
 if(previous&&!fresh)return previous;
 const middle=(minimum+maximum)/2,span=Math.max(20,maximum-minimum+6),low=middle-span/2,high=middle+span/2;
 const alpha=previous?1-Math.exp(-Math.max(0,now-previous.time)/8):1;
 const scale={low:previous?Math.min(low,previous.low+(low-previous.low)*alpha):low,high:previous?Math.max(high,previous.high+(high-previous.high)*alpha):high,time:now};
 rfDisplayScales.set(id,scale);return scale;
}
// Preserve both measurements at receiver resolution so switching views retains the minute.
let narrowHistory={range:'',start:Infinity,rows:new Map()};
let narrowMeasure='waterfall', expandedWaterfall=null;
// Play measured rows behind acquisition so one-second network batches overlap.
const sweepPlayback={rows:[],batch:null,ink:null,layer:null,offset:0};
function rfPixelColumns(ctx,w){
 return Math.max(1,Math.floor(w*Math.min(1,ctx.canvas.getBoundingClientRect().width*(window.devicePixelRatio||1)/ctx.canvas.width)));
}
function scrollSweeps(ctx,batch,w,top,height,ink){
 const state=sweepPlayback;
 if(state.batch!==batch){
  const last=state.rows.at(-1)?.stamp;
  const incoming=batch.rows;
  if(!last || state.bins!==batch.bins || state.low!==batch.low_hz || state.width!==batch.bin_width_hz){
   state.rows=[];state.offset=null;state.playhead=-Infinity;state.low=batch.low_hz;state.width=batch.bin_width_hz;
  }
  const tail=state.rows.at(-1)?.stamp;
  for(const [stamp,pixels] of incoming){
   if(!tail || stamp>tail)state.rows.push({stamp,time:Date.parse(stamp.replace(' ','T')+'Z')/1000,pixels});
  }
  state.rows=state.rows.slice(-420);state.bins=batch.bins;state.batch=batch;state.layer=null;
  if(state.offset===null)state.offset=batch.timestamp-state.rows.at(-1).time;
 }
 const rows=state.rows;
 const width=Math.min(batch.bins,rfPixelColumns(ctx,w));
 if(!state.layer || state.ink!==ink || state.layer.width!==width){
  const layer=document.createElement('canvas');layer.width=width;layer.height=rows.length;
  const lc=layer.getContext('2d'),image=lc.createImageData(layer.width,layer.height);
  const rgb=[1,3,5].map(start=>parseInt(ink.slice(start,start+2),16));
  rows.forEach((row,i)=>{
   const bins=atob(row.pixels),base=(rows.length-1-i)*layer.width*4;
   for(let x=0;x<width;x++){
    let peak=0;
    for(let i=Math.floor(x*bins.length/width);i<Math.floor((x+1)*bins.length/width);i++)peak=Math.max(peak,bins.charCodeAt(i));
    const k=base+x*4;image.data[k]=rgb[0];image.data[k+1]=rgb[1];image.data[k+2]=rgb[2];
    image.data[k+3]=Math.max(0,peak-1)*255/254;
   }
  });
  lc.putImageData(image,0,0);state.layer=layer;state.ink=ink;
 }
 const target=state.playhead=Math.max(state.playhead,rfNow()-state.offset-2.2);
 let i=rows.length-1;while(i>=0 && rows[i].time>target)i--;
 if(i<0)return;
 const fraction=i+1<rows.length?Math.min(1,(target-rows[i].time)/(rows[i+1].time-rows[i].time)):0;
 const start=rows.length-1-i-fraction;
 ctx.imageSmoothingEnabled=false;
 ctx.drawImage(state.layer,0,start,width,120,0,top,w,height);
}
// The source PNG has one row per 1/9 second, including empty time slots.
const timedWaterfall={latest:-Infinity,bitmap:null,anchor:null};
function drawTimedWaterfall(ctx,batch,w,h,ink,range){
 const view=timedWaterfall,display=batch?.display;
 if(display && display.end_slot>view.latest){
  view.latest=display.end_slot;
  const image=new Image();
  image.onload=()=>{
   if(display.end_slot!==view.latest)return;
   const layer=document.createElement('canvas');layer.width=image.width;layer.height=image.height;
   const lc=layer.getContext('2d');lc.drawImage(image,0,0);
   view.samples=lc.getImageData(0,0,layer.width,layer.height).data;
   view.stamps=display.mode==="iq_survey"?display.stamps:null;view.bitmap=layer;view.end=display.end_slot;view.tint=null;
   if(view.anchor===null)view.anchor=rfNow()-performance.now()/1000;
  };
  image.onerror=()=>{if(view.latest===display.end_slot)view.latest=-Infinity;};
  image.src='data:image/png;base64,'+display.png;
 }
 ctx.fillStyle=ink;
 let visibleLines=0;
 if(view.bitmap){
  const height=h-68, rect=ctx.canvas.getBoundingClientRect();
  const width=view.bitmap.width-1;
  const lines=Math.max(1,Math.min(540,Math.round(height*rect.height/h)));
  visibleLines=lines;
  if(view.tint!==ink){
   const layer=document.createElement('canvas');layer.width=width+1;layer.height=view.bitmap.height;
   const lc=layer.getContext('2d'),pixels=lc.createImageData(layer.width,layer.height);
   const rgb=[1,3,5].map(start=>parseInt(ink.slice(start,start+2),16));
   for(let i=0;i<pixels.data.length;i+=4){
    const value=view.samples[i];
    pixels.data[i]=rgb[0];pixels.data[i+1]=rgb[1];pixels.data[i+2]=rgb[2];
    pixels.data[i+3]=i%(layer.width*4)===0?(value?0:180):Math.max(0,value-1)*255/254;
   }
   lc.putImageData(pixels,0,0);view.colored=layer;view.tint=ink;
  }
  const now=view.anchor+performance.now()/1000, start=view.stamps?0:view.end-Math.floor((now-2.2)*9);
  ctx.imageSmoothingEnabled=true;
  ctx.drawImage(view.colored,1,start,width,lines,6,35,w-6,height);
  ctx.drawImage(view.colored,0,start,1,lines,0,35,3,height);
  if(start<0)ctx.fillRect(0,35,3,Math.min(height,-start*height/lines));
 }
 ctx.fillText(range.map(v=>(v/1e6).toFixed(0)).join('–')+' MHz',6,22);
 ctx.textAlign='right';ctx.fillText('Newest',w,22);if(visibleLines)ctx.fillText('−'+Math.round(view.stamps?view.stamps[0]-view.stamps[Math.min(visibleLines-1,view.stamps.length-1)]:visibleLines/9)+' s',w,h-8);ctx.textAlign='left';
 const fresh=!!view.bitmap && rfNow()-(view.stamps?view.stamps[0]:view.end/9)<5;
 ctx.fillText(fresh?'Waterfall':view.bitmap?'Receiver stale':'Waiting for sweeps',6,h-8);return fresh;
}
function paintNarrowWaterfall(ctx,data,w,h,ink,expanded=false){
 const now=Math.floor(rfNow()), stamp=Math.floor(data.timestamp), range=data.range_hz.join('/');
 if(range!==narrowHistory.range)narrowHistory={range,start:Infinity,rows:new Map()};
 const history=narrowHistory;
 for(const t of history.rows.keys())if(t<=now-60)history.rows.delete(t);
 if(Number.isFinite(stamp)&&stamp<=now&&now-stamp<5){
  history.start=Math.min(history.start,stamp);
  history.rows.set(stamp,{average_power_db:data.average_power_db,maximum_db:data.maximum_db});
 }
 if(narrowMeasure==='waterfall'||(narrowMeasure==='sweep'&&data.sweeps?.display?.mode==='iq_survey'))return drawTimedWaterfall(ctx,data.sweeps,w,h,ink,data.range_hz);
 if(narrowMeasure==='sweep'){
  const batch=data.sweeps||sweepPlayback.batch, rows=batch?.rows||[], top=35, height=h-68;
  ctx.fillStyle=ink;
  if(!rows.length){ctx.fillText('Waiting for receiver sweeps',0,22);return false;}
  scrollSweeps(ctx,batch,w,top,height,ink);
  ctx.fillText(data.range_hz.map(hz=>(hz/1e6).toFixed(0)).join('–')+' MHz',0,22);
  ctx.textAlign='right';ctx.fillText('Newest',w,22);ctx.fillText(rows.length+' sweeps',w,h-8);ctx.textAlign='left';
  const fresh=rfNow()-batch.timestamp<5;ctx.fillText(fresh?'Individual sweeps':'Receiver stale',0,h-8);
  return fresh;
 }
 const width=Math.min(rfPixelColumns(ctx,w-(expanded?9:12)),Math.max(1,data.average_power_db?.length||data.maximum_db?.length||1));
 const layer=document.createElement('canvas');layer.width=width;layer.height=60;
 const lc=layer.getContext('2d'),pixels=lc.createImageData(width,60);
 const rgb=[1,3,5].map(start=>parseInt(ink.slice(start,start+2),16));
 const gutter=expanded?9:12,top=35,height=h-68;
 ctx.fillStyle=ink;
 for(let y=0;y<60;y++){
  const t=now-y,row=history.rows.get(t)?.[narrowMeasure];
  if(!row?.length||!row.some(Number.isFinite)){
   if(t>=history.start)ctx.fillRect(0,top+y*height/60,gutter*.6,Math.max(1,height/60*.7));
   continue;
  }
  for(let x=0;x<width;x++){
   // Preserve the strongest frequency bin within each column, for either statistic.
   let value=-Infinity;
   for(let i=Math.floor(x*row.length/width);i<Math.max(Math.floor(x*row.length/width)+1,Math.floor((x+1)*row.length/width));i++){
    if(Number.isFinite(row[i]))value=Math.max(value,row[i]);
   }
   const k=(y*width+x)*4;
   pixels.data.set(rgb,k);pixels.data[k+3]=255*Math.max(0,Math.min(1,(value+80)/40));
  }
 }
 lc.putImageData(pixels,0,0);ctx.imageSmoothingEnabled=false;
 ctx.drawImage(layer,gutter,top,w-gutter,height);
 ctx.save();ctx.globalAlpha=.35;for(const y of [top,top+height/2,top+height])ctx.fillRect(gutter,y,w-gutter,1);ctx.restore();
 ctx.fillText(data.range_hz.map(hz=>(hz/1e6).toFixed(0)).join('–')+' MHz',gutter,22);
 ctx.textAlign='right';ctx.fillText('Now',w,22);ctx.fillText('−60 s',w,h-8);ctx.textAlign='left';
 ctx.fillText(now-stamp>=5?'Receiver stale':narrowMeasure==='average_power_db'?(data.average_power_db?.length?'Average power':'Awaiting power data'):'Peak',gutter,h-8);
 return now-stamp<5;
}
function drawExpandedWaterfall(){
 if(!expandedWaterfall||expandedWaterfall.hidden)return;
 const c=expandedWaterfall.querySelector('canvas'),ctx=c.getContext('2d');
 const width=Math.max(1,Math.round(c.clientWidth)),height=Math.max(100,Math.round(c.clientHeight));
 if(c.width!==width)c.width=width;if(c.height!==height)c.height=height;ctx.clearRect(0,0,width,height);
 const ink=rfPalette().ink;expandedWaterfall.style.color=ink;
 ctx.fillStyle=ink;ctx.font='13px "IBM Plex Mono", monospace';
 if(rfLast.narrow?.range_hz)paintNarrowWaterfall(ctx,rfLast.narrow,c.width,c.height,ink,true);
 else ctx.fillText('Waiting for receiver',10,24);
}
if(window.FIELD_PUBLIC_READ_ONLY!==true && $('rfNarrow') && $('liveViewer')){
 const trigger=$('rfNarrow'),viewer=$('liveViewer');
 trigger.tabIndex=0;trigger.setAttribute('role','button');trigger.setAttribute('aria-label','Expand L-band waterfall');
 trigger.setAttribute('aria-expanded','false');trigger.title='Expand L-band waterfall';
 const panel=document.createElement('section');panel.className='expanded-waterfall';panel.id='expandedWaterfall';panel.hidden=true;
 panel.setAttribute('aria-label','Expanded L-band waterfall');trigger.setAttribute('aria-controls',panel.id);
 panel.innerHTML='<div class="waterfall-toolbar"><label>Power <select aria-label="Waterfall power"><option value="waterfall">Waterfall</option><option value="sweep">Individual sweeps</option><option value="average_power_db">Average power</option><option value="maximum_db">Peak</option></select></label><button type="button">Close</button></div><canvas aria-label="L-band signal power over time"></canvas><small>−86 to −55 dB · One row per completed band scan</small>';
 viewer.append(panel);expandedWaterfall=panel;
 const close=panel.querySelector('button'),select=panel.querySelector('select');
 function toggle(open){
  panel.hidden=!open;viewer.classList.toggle('waterfall-expanded',open);trigger.setAttribute('aria-expanded',String(open));
  if(open){drawExpandedWaterfall();close.focus();}else trigger.focus();
 }
 trigger.onclick=()=>toggle(true);
 trigger.onkeydown=e=>{if(['Enter',' '].includes(e.key)){e.preventDefault();toggle(true);}};
 close.onclick=()=>toggle(false);
 document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!panel.hidden)toggle(false);});
 select.onchange=()=>{narrowMeasure=select.value;panel.querySelector('small').textContent=narrowMeasure==='waterfall'?'−86 to −55 dB · One row per completed band scan':narrowMeasure==='sweep'?'−80 to −40 dB · One row per receiver sweep':'−80 to −40 dB · Left-edge marks indicate missing data';renderRF();};
 new ResizeObserver(drawExpandedWaterfall).observe(panel);
}
function paintRF(id,data){const palette=rfPalette();for(const id of ['rfOverlay','sessionLabel','sessionStatus'])$(id).style.color=palette.ink;const controls=$('cameraControls');if(controls)controls.style.color=palette.ink;$('rfOverlay').style.background='transparent';const canvas=$(id);if(canvas.closest('#liveTelemetry')){const target=Math.max(140,Math.round(canvas.clientHeight/Math.max(1,canvas.clientWidth)*canvas.width));if(canvas.height!==target)canvas.height=target;}const ctx=canvas.getContext('2d'),w=canvas.width,h=canvas.height,plotBottom=h-33,plotHeight=plotBottom-35;ctx.clearRect(0,0,w,h);ctx.font='20px "IBM Plex Mono", monospace';ctx.fillStyle=palette.ink;const range=data?.range_hz,values=data?.maximum_db||data?.average_db;const age=Math.max(0,rfNow()-(data?.timestamp||0)),fresh=age<5;if(!range||!Array.isArray(values)){ctx.fillText((id==='rfNarrow'?'Narrow band':'Wide band')+' · waiting for receiver',0,70);return false}if(id==='rfNarrow'&&values.length)return paintNarrowWaterfall(ctx,data,w,h,palette.ink);ctx.fillText((range[0]/1e6).toFixed(0)+'–'+(range[1]/1e6).toFixed(0)+' MHz',0,22);ctx.textAlign='right';const displayed=[];for(let x=0;x<w;x++){let peak=-Infinity;for(let i=Math.floor(x*values.length/w);i<Math.max(Math.floor(x*values.length/w)+1,Math.floor((x+1)*values.length/w));i++)if(typeof values[i]==='number'&&Number.isFinite(values[i]))peak=Math.max(peak,values[i]);if(Number.isFinite(peak))displayed.push(peak);}const axis=rfDisplayScale(id,displayed,performance.now()/1000,fresh);ctx.fillText(axis.high.toFixed(1)+' dB',w,22);ctx.fillText(axis.low.toFixed(1)+' dB',w,h-8);ctx.textAlign='left';ctx.strokeStyle=palette.ink;ctx.lineWidth=2;for(const y of [35,(35+plotBottom)/2,plotBottom]){ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(w,y);ctx.stroke()}ctx.strokeStyle=palette.ink;ctx.lineWidth=2;ctx.beginPath();let pen=false;const plotWidth=w;for(let x=0;x<plotWidth;x++){const start=Math.floor(x*values.length/plotWidth),end=Math.max(start+1,Math.floor((x+1)*values.length/plotWidth));let peak=-Infinity;for(let i=start;i<end;i++){const v=values[i];if(typeof v==='number'&&Number.isFinite(v))peak=Math.max(peak,v)}if(!Number.isFinite(peak)){pen=false;continue}const y=plotBottom-Math.max(0,Math.min(1,(peak-axis.low)/(axis.high-axis.low)))*plotHeight;if(pen)ctx.lineTo(x,y);else{ctx.moveTo(x,y);pen=true}}ctx.stroke();if(id==='rfWide')paintRFContext(ctx,range,plotWidth,plotHeight,palette.ink);if(!fresh){ctx.fillStyle=palette.ink;ctx.fillText('Last reading '+Math.floor(age)+'s ago · reconnecting',0,h-8)}return fresh}
async function pollRF(){if(document.hidden||mode!=='live'||rfPolling)return;rfPolling=true;try{const data=await api('/api/live/rf',undefined,window.FIELD_PUBLIC_READ_ONLY===true?45000:4000);if(Number.isInteger(data.local_hour))rfLocalHour=data.local_hour;if(Number.isFinite(data.server_epoch)){rfServerEpoch=data.server_epoch;rfServerReceived=performance.now()}for(const role of ['narrow','wide'])if(data.receivers?.[role])rfLast[role]=data.receivers[role];renderRF()}catch{renderRF(true)}finally{rfPolling=false}}
setInterval(pollRF,1000);
function animateWaterfall(){
 if(!document.hidden && mode==='live' && (narrowMeasure==='waterfall'||narrowMeasure==='sweep') && rfLast.narrow){
  if(expandedWaterfall && !expandedWaterfall.hidden)drawExpandedWaterfall();
  else{
   const canvas=$('rfNarrow'),ctx=canvas.getContext('2d'),ink=rfPalette().ink;
   ctx.clearRect(0,0,canvas.width,canvas.height);ctx.fillStyle=ink;
   paintNarrowWaterfall(ctx,rfLast.narrow,canvas.width,canvas.height,ink);
  }
 }
 requestAnimationFrame(animateWaterfall);
}
requestAnimationFrame(animateWaterfall);

function resetSuggestions(){suggestions=[];activeSuggestion=null;suggestionNext=null;$('suggestionFrame').replaceChildren(option('','Load suggestions first'));$('suggestionStatus').textContent='';$('useSuggestion').disabled=true;$('moreSuggestions').hidden=true;}
async function loadSuggestions(after=-1){if(!current)return;const id=current.id;$('loadSuggestions').disabled=true;$('suggestionStatus').textContent='Matching suggestions to original video frames…';try{const result=await api('/api/recognition/proposals?id='+id+'&after='+after,undefined,180000);if(current?.id!==id)return;suggestions=result.items||[];activeSuggestion=null;suggestionNext=result.next_after;$('suggestionFrame').replaceChildren(option('','Choose an observation'),...suggestions.map((s,i)=>option(String(i),`${s.time.toFixed(3)} s · Track ${s.track_id.slice(0,6)} · ${pretty(s.suggested_label)}${s.ambiguous_link?' · uncertain link':''}`)));$('suggestionLabel').replaceChildren(option('','Choose a label'),...state.labels.map(label=>option(label,pretty(label))));$('suggestionStatus').textContent=result.message+(result.native_frames?` ${result.analyzed_frames}/${result.native_frames} native frames have committed recognition results; ${result.total_suggestions} suggestions.`:'');$('moreSuggestions').hidden=suggestionNext===null||suggestionNext===undefined;$('useSuggestion').disabled=true;}catch(e){if(current?.id===id)$('suggestionStatus').textContent=e.message;}finally{$('loadSuggestions').disabled=false;}}
$('loadSuggestions').onclick=()=>loadSuggestions();$('moreSuggestions').onclick=()=>loadSuggestions(suggestionNext);
$('suggestionFrame').onchange=()=>{const value=$('suggestionFrame').value;activeSuggestion=value===''?null:suggestions[Number(value)];if(!activeSuggestion){draw();return;}video.pause();resetSelection();video.currentTime=activeSuggestion.time;const prior=drafts.find(d=>d.track_id===activeSuggestion.track_id);$('suggestionLabel').value=prior?.label||(state.labels.includes(activeSuggestion.suggested_label)?activeSuggestion.suggested_label:'');scheduleCapture();};
$('suggestionLabel').onchange=()=>draw();
$('useSuggestion').onclick=()=>{const s=activeSuggestion,label=$('suggestionLabel').value;if(!s||!frozen?.native||Math.abs(s.time-frozen.time)>=.001||!state.labels.includes(label)){notice('Wait for the original frame and choose its label.',true);return;}if(drafts.some(d=>d.id===s.id)){notice('This observation is already in your review.');return;}const prior=drafts.find(d=>d.track_id===s.track_id);if(prior&&prior.label!==label){notice('This track already has a different label. Correct the track label below or draw a separate object.',true);return;}drafts.push({id:s.id,track_id:s.track_id,time:s.time,bounds:s.bounds,label});persistDrafts();activeSuggestion=null;draw();notice('Box added to your review. Confirm more frames from this track, then choose Next to save.');};

let recognitionPolling=false;
async function pollRecognition(){if(document.hidden||mode!=='live'||recognitionPolling)return;recognitionPolling=true;try{const r=await api('/api/recognition/status',undefined,4000);$('recognitionStatus').textContent=r.error?'Local recognition paused: '+r.error:`Local recognition: ${(r.analyzed_frames||0).toLocaleString()} native frames examined, ${(r.classified_proposals||0).toLocaleString()} objects classified. Backlog: ${(r.backlog_frames||0).toLocaleString()} frames; delivery latency: ${Number(r.latency_seconds||0).toFixed(1)} s. Labels are suggestions; recording remains provisional.`;}catch{$('recognitionStatus').textContent='Local recognition status unavailable.';}finally{recognitionPolling=false;}}
setInterval(pollRecognition,1000);
window.addEventListener('station-reconnected',e=>{token=e.detail.token;});

const standbyEmblem=document.querySelector('.test-emblem');if(standbyEmblem){let retries=0;standbyEmblem.addEventListener('error',()=>{if(retries++<3)setTimeout(()=>{standbyEmblem.src=standbyEmblem.getAttribute('src')},10000*retries)});}
