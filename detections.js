'use strict';
(()=>{
 const $=id=>document.getElementById(id),views=[['starred','Starred'],['all','All'],['anomalous','Anomalous'],['not_anomalous','Not Anomalous'],['needs_review','Machine-only review'],['human_reviewed','Human-reviewed'],['human_reviewed_anomalous','Human-reviewed anomalous']];
 let view=new URLSearchParams(location.search).get('view')||'all',token='',cursor='',more=true,loading=false,version=0,anchor=null,draining=false;
 if(!views.some(([v])=>v===view))view='all';
 window.REVIEW_FILTERS.enableStarred(views.some(([v])=>v==='starred'));view=window.REVIEW_FILTERS.view();
 const rows=new Map(),selected=new Set(),pending=new Map(),deleting=new Set(),starring=new Set(),deletedIds=new Set(),dismissed=new Set(),prefix='field-station.object-review.';
 const retainedFields=['id','kind','label','human_reviewed','object_type','satellite_prediction','motion_prediction','created','image_url','frame_url','frame_bounds','review_url','starred','archive_url','archive_bundle_url','archive_bundle_updating'];
 function persist(item){const row=Object.fromEntries(retainedFields.filter(k=>item.row[k]!==undefined).map(k=>[k,item.row[k]]));try{localStorage.setItem(prefix+item.body.request_id,JSON.stringify({...item,row,durable:undefined}));item.durable=true;return true;}catch{item.durable=false;return false;}}
 function forget(key){try{localStorage.removeItem(key);}catch{}}
 window.addEventListener('beforeunload',e=>{if([...pending.values()].some(i=>i.durable===false)){e.preventDefault();e.returnValue='';}});
 const pretty=label=>label==='satellite'?'Satellite':label==='anomalous'?'Anomalous':'Not Anomalous';
 const el=(tag,text)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n;};
 async function api(path,body){
  const read=!body;
  for(let attempt=0;;attempt++){
   try{
    const response=await fetch(path,{
     signal:AbortSignal.timeout(path==='/api/objects/labels'?180000:30000),
     ...(body?{method:'POST',headers:{'Content-Type':'application/json','X-Lab-Token':token},body:JSON.stringify(body)}:{})
    });
    if(!response.ok){
     const detail=await response.json().catch(()=>({}));
     const error=Error(detail.error||'Request failed');error.status=response.status;throw error;
    }
    return await response.json();
   }catch(e){
    const network=e.name==='AbortError'||e.name==='TimeoutError'||e instanceof TypeError;
    const retryable=network||[502,503,504].includes(e.status);
    if(read&&retryable&&attempt===0&&navigator.onLine!==false){
     await new Promise(resolve=>setTimeout(resolve,350));continue;
    }
    if(!network)throw e;
    const error=Error(read?'Connection to the station is delayed. Retrying automatically.':'Connection interrupted. Labels will retry; keep this page open until saves are confirmed.');
    error.transient=true;throw error;
   }
  }
 }
 let noticeTimer;function notice(text){clearTimeout(noticeTimer);$('queueSaved').textContent=text;$('queueToast').hidden=false;if(!pending.size)noticeTimer=setTimeout(()=>{$('queueToast').hidden=true;},6000);}
 function saving(id){return pending.has(id)&&!pending.get(id).failed;}
 function progress(){
  if(!pending.size)return;
  const items=[...pending.values()],failed=items.filter(i=>i.failed).length;
  const missing=items.filter(i=>!i.failed&&missingCropFailure(i.error)).length;
  const waiting=items.length-failed-missing,parts=[];
  if(waiting)parts.push(waiting+' waiting for confirmation');
  if(missing)parts.push(missing+' awaiting original frames (labels will retry automatically)');
  if(failed)parts.push(failed+' need attention; choose a label on the returned frames to retry.');
  if(items.some(i=>i.durable===false))parts.push('Browser storage unavailable; keep this page open.');
  notice(parts.join(' · '));
 }
 function restore(item){dismissed.delete(item.row.id);if(!deletedIds.has(item.row.id)&&matches(item.row)&&!rows.has(item.row.id)){rows.set(item.row.id,item.row);$('detectionQueue').prepend(card(item.row));}renderCanvas();}
 function storageFailure(message){return /\[Errno (28|69|122)\]|no space left on device|disk quota exceeded/i.test(message||'');}
 function databaseBusy(message){return /database(?: table| schema)? is (?:locked|busy)/i.test(message||'');}
 function missingCropFailure(message){return /Original review image could not be recovered|\[Errno 2\].*notifications\/outbox\/.*native-object\.png/i.test(message||'');}
 function retrySave(item,error,delay=30000){item.failed=false;item.error=error;item.attempts=0;item.retryAt=Date.now()+delay;persist(item);}
 function fail(item,message){item.failed=true;item.error=message;persist(item);restore(item);}
 function matches(row){return window.REVIEW_FILTERS.matches(row);}
 const indexingMessage='Updating library…';
 let libraryMessage='Loading detections…';
 const canvasStatus=$('queueStatus'),reviewCanvas=canvasStatus.parentElement;
 function centerCanvasStatus(){
  if(!canvasStatus.textContent)return;
  const rect=reviewCanvas.getBoundingClientRect(),viewport=window.visualViewport;
  const viewportTop=viewport?.offsetTop||0;
  const headerBottom=document.querySelector('.station-header')?.getBoundingClientRect().bottom||0;
  const top=Math.max(rect.top,viewportTop,headerBottom);
  const bottom=Math.min(rect.bottom,viewportTop+(viewport?.height||innerHeight));
  if(bottom>top)canvasStatus.style.setProperty('--review-label-y',((top+bottom)/2-rect.top)+'px');
 }
 new ResizeObserver(centerCanvasStatus).observe(reviewCanvas);
 window.addEventListener('scroll',centerCanvasStatus,{passive:true});
 window.addEventListener('resize',centerCanvasStatus);
 window.visualViewport?.addEventListener('resize',centerCanvasStatus);
 window.visualViewport?.addEventListener('scroll',centerCanvasStatus);
 function renderCanvas(message=libraryMessage){
  libraryMessage=message;
  const node=$('queueStatus'),empty=!message&&!rows.size&&!more;
  const visibleMessage=rows.size&&message===indexingMessage?'':message;
  const text=visibleMessage||(empty?(view==='manual_recordings'?'No manual recordings.':'No objects in this view.'):'');
  node.toggleAttribute('data-empty',empty);
  if(node.textContent!==text){node.textContent=text;centerCanvasStatus();}
 }
 function libraryStatus(data){
  if(data.ready===false&&data.index_error)return 'Library could not be loaded: '+data.index_error;
  if(data.indexing)return indexingMessage;
  return data.ready===false?'Loading the object library…':'';
 }
 function selection(){
  renderCanvas();
  const cards=new Map([...$('detectionQueue').children].map(n=>[n.dataset.id,n]));for(const [id,row] of rows){const card=cards.get(id);if(!card)continue;card.classList.toggle('selected',selected.has(id));const checkbox=card.querySelector('.frame-select');if(checkbox)checkbox.checked=selected.has(id);card.querySelectorAll('button,input').forEach(b=>b.disabled=b.dataset.bundleUpdating==='true'||saving(id)||deleting.has(id)||starring.has(id));}
  $('bulkReview').hidden=!selected.size;$('selectionCount').textContent=selected.size+' selected';
 }
 function select(id,event){if(saving(id)||deleting.has(id))return;const ids=[...rows.keys()],a=ids.indexOf(anchor),b=ids.indexOf(id);if(event.shiftKey&&a>=0){for(const k of ids.slice(Math.min(a,b),Math.max(a,b)+1))if(!saving(k))selected.add(k);}else{selected.has(id)?selected.delete(id):selected.add(id);anchor=id;}selection();}
 function guardReviewClicks(region){
  let pressed=null, previous=null;
  const controlOf=event=>event.target.closest('button,input,a');
  region.addEventListener('pointerdown',event=>{
   if(event.isPrimary && event.button===0)pressed={control:controlOf(event),type:event.pointerType};
  },true);
  region.addEventListener('pointercancel',()=>{pressed=null;},true);
  region.addEventListener('click',event=>{
   const down=pressed;pressed=null;
   if(event.detail===0 && !event.pointerType){previous=null;return;} // Keyboard and assistive activation.
   const control=controlOf(event),owner=event.target.closest('.detection-card,#bulkReview');
   if(!owner || event.button!==0)return;
   const type=event.pointerType||down?.type||'mouse';
   // A card can move, or the bulk toolbar can open beneath the same gesture.
   const repeated=previous && previous.type===type && (previous.owner!==owner || previous.control===control)
    && (event.timeStamp-previous.time<=500 || event.detail>1)
    && Math.hypot(event.clientX-previous.x,event.clientY-previous.y)<=(type==='touch'?16:8);
   if((down && down.control!==control) || repeated){
    event.preventDefault();event.stopImmediatePropagation();return;
   }
   if(control)previous={owner,control,type,time:event.timeStamp,x:event.clientX,y:event.clientY};
  },true);
  region.addEventListener('wheel',()=>{previous=null;},{passive:true});
 }
 guardReviewClicks($('detectionQueue').closest('main'));
 const thumbnailQueue=new Map(),loadingThumbnails=new Set(),nearbyThumbnails=new WeakSet();
 let thumbnailTick=0;
 // Observe the sized image button even before its child has a source.
 const thumbnailObserver=new IntersectionObserver(entries=>{
  for(const entry of entries){
   if(entry.isIntersecting)nearbyThumbnails.add(entry.target);
   else nearbyThumbnails.delete(entry.target);
  }
  scheduleThumbnails();
 },{rootMargin:'400px 0px'});
 function stopObserving(button){
  thumbnailObserver.unobserve(button);
  nearbyThumbnails.delete(button);
 }
 function scheduleThumbnails(){
  if(thumbnailTick||document.hidden)return;
  thumbnailTick=requestAnimationFrame(()=>{
   thumbnailTick=0;
   if(document.hidden)return;
   for(const img of loadingThumbnails)if(!img.isConnected)loadingThumbnails.delete(img);
   const near=[];
   for(const [img,url] of thumbnailQueue){
    const button=img.parentElement;
    if(!img.isConnected){thumbnailQueue.delete(img);if(button)stopObserving(button);continue;}
    if(!nearbyThumbnails.has(button))continue;
    const box=button.getBoundingClientRect();
    near.push({img,url,distance:Math.max(0,-box.bottom,box.top-window.innerHeight)});
   }
   near.sort((a,b)=>a.distance-b.distance);
   for(const {img,url} of near){
    if(loadingThumbnails.size>=4)break;
    thumbnailQueue.delete(img);stopObserving(img.parentElement);
    loadingThumbnails.add(img);img.src=url;
   }
  });
 }
 document.addEventListener('visibilitychange',scheduleThumbnails);
 function queueThumbnail(img,url){
  thumbnailQueue.set(img,url);thumbnailObserver.observe(img.parentElement);scheduleThumbnails();
 }
 function finishThumbnail(img){loadingThumbnails.delete(img);scheduleThumbnails();}
 function thumbnail(image,url,alt){
  const source=new URL(url,location.href);
  if(source.origin===location.origin&&source.pathname==='/api/label-queue/image'&&!source.searchParams.has('full')){source.searchParams.set('thumb','1');url=source.href;}
  const img=el('img'),status=el('span');let attempts=0,timer=null,failed=false;
  img.alt=alt;img.loading='eager';img.decoding='async';status.hidden=true;status.setAttribute('role','status');status.style.cssText='position:absolute;inset:0;align-items:center;justify-content:center;padding:16px;display:none;font-size:12px';
  function message(text){status.textContent=text;status.hidden=!text;status.style.display=text?'flex':'none';img.style.visibility=text?'hidden':'';}
  function retry(){if(!image.isConnected)return;clearTimeout(timer);failed=false;img.loading='eager';message('Retrying thumbnail…');const next=new URL(url,location.href);next.searchParams.set('_thumbnail_retry',Date.now()+'-'+attempts);queueThumbnail(img,next.href);}
  img.onload=()=>{finishThumbnail(img);failed=false;clearTimeout(timer);message('');};
  img.onerror=()=>{finishThumbnail(img);failed=true;message('Thumbnail unavailable · retrying…');const delays=[1000,3000,8000,20000];if(attempts<delays.length)timer=setTimeout(retry,delays[attempts++]);else message('Thumbnail unavailable · click to retry');};
  image.addEventListener('click',event=>{if(!failed)return;event.preventDefault();event.stopImmediatePropagation();attempts=0;retry();},true);
  image.append(img,status);queueThumbnail(img,url);
 }
 function showPinMark(card,pinned){
  const existing=card.querySelector('.pin-mark');
  if(!pinned){existing?.remove();return;}
  if(existing)return;
  const mark=el('span');mark.className='pin-mark';mark.setAttribute('role','img');mark.setAttribute('aria-label','Pinned');mark.title='Pinned';
  mark.innerHTML='<svg aria-hidden="true" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"><g transform="rotate(34 12 12)"><path d="M8 3h8l-1 3v4l3 3v2H6v-2l3-3V6z" fill="currentColor"/><path d="M12 15v6"/></g></svg>';
  if(card.classList.contains('manual-recording-card'))card.querySelector('h2').prepend(mark);
  else card.querySelector('.detection-footer').append(mark);
 }
 function pinButton(row){
  const button=el('button',row.pinned_at?'Unpin':'Pin');button.type='button';button.className='review-pin';
  button.setAttribute('aria-pressed',String(!!row.pinned_at));
  let submitting=false;
  button.onclick=async event=>{
   event.stopPropagation();if(submitting)return;
   submitting=true;button.disabled=true;
   try{
    const result=await api('/api/objects/pin',{id:row.id,pinned:!row.pinned_at});
    row.pinned_at=result.pinned_at;button.textContent=row.pinned_at?'Unpin':'Pin';button.setAttribute('aria-pressed',String(!!row.pinned_at));
    const grid=$('detectionQueue'),node=button.closest('article');
    if(node)showPinMark(node,row.pinned_at);
    if(node?.parentNode===grid){
     const next=[...grid.children].find(n=>{
      const other=rows.get(n.dataset.id);if(!other||other.id===row.id)return false;
      return (other.pinned_at||0)<row.pinned_at||((other.pinned_at||0)===row.pinned_at&&(other.created<row.created||other.created===row.created&&other.id<row.id));
     });
     grid.insertBefore(node,next||null);
    }
    notice(row.pinned_at?'Pinned to top.':'Pin removed.');
   }catch(error){notice('Pin needs attention: '+error.message);}
   finally{submitting=false;button.disabled=false;}
  };return button;
 }
 function manualCard(row){
  const n=el('article');n.className='detection-card manual-recording-card';n.dataset.id=row.id;
  const heading=el('h2',new Date(row.created*1000).toLocaleString([], {month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}));
  const state=el('span',row.state==='recording'?'Recording':row.state==='ready'?'Ready':row.state==='failed'?'Preparation needs attention':'Preparing video');state.className='manual-state';
  const duration=Number(row.duration_seconds),meta=el('p',Number.isFinite(duration)&&duration>0?Math.floor(duration/60)+'m '+Math.round(duration%60)+'s':'Manual recording');
  n.append(heading,state,meta);showPinMark(n,row.pinned_at);
  if(row.deletion?.state){state.textContent='Deleting';n.append(el('p',row.deletion.error?'Deletion will retry: '+row.deletion.error:row.deletion.state==='removing_from_archive'?'Removing from Internet Archive…':'Deleting recording and its Internet Archive upload…'));return n;}
  if(window.FIELD_PUBLIC_READ_ONLY!==true&&row.state!=='recording'){
   const remove=el('button','Delete recording');remove.type='button';remove.className='delete-manual-recording';
   remove.onclick=async()=>{if(!confirm('Delete this manual recording and remove its Internet Archive upload? Saved training frames and labels will remain.'))return;remove.disabled=true;deleting.add(row.id);try{const result=await api('/api/manual-recordings/delete',{session_id:row.session_id});row.deletion=result;const replacement=manualCard(row);n.replaceWith(replacement);notice('Deletion requested. Internet Archive removal will retry automatically until confirmed.');}catch(error){remove.disabled=false;notice('Delete needs attention: '+error.message);}finally{deleting.delete(row.id);}};
   n.append(remove);
  }
  if(window.FIELD_PUBLIC_READ_ONLY!==true)n.append(pinButton(row));
  if(row.video_url){const video=el('video');video.controls=true;video.playsInline=true;video.preload='none';video.src=row.video_url;video.setAttribute('aria-label','Manual recording from '+heading.textContent);n.append(video);const download=el('a','Download video');download.href=row.video_url;download.download=row.session_id+'.mp4';n.append(download);}
  else n.append(el('p',row.state==='recording'?'Video will be available when recording stops.':row.state==='failed'?'Original footage is retained.':'Preparing the full-quality video…'));
  if(row.review_url){const link=el('a','Review video');link.href=row.review_url;n.append(link);}
  if(row.label)n.append(el('p',pretty(row.label)+' · Human-reviewed recording'));
  if(row.archive_url){const a=el('a','Internet Archive');a.href=row.archive_url;a.target='_blank';a.rel='noopener noreferrer';n.append(a);}
  if(row.upload_state&&!['verified','retaining','cleaned'].includes(row.upload_state))n.append(el('p',row.upload_state==='verifying'?'Verifying Internet Archive upload…':row.upload_state==='uploading'||row.upload_state==='completing'?'Uploading to Internet Archive…':'Preparing Internet Archive upload…'));
  return n;
 }
 function modelResults(row){
  const models=el('div');models.className='object-model-results';models.setAttribute('aria-label','Current model classifications');
  if(row.human_reviewed && (row.label==='satellite'||(row.label==='not_anomalous' && row.object_type==='satellite')))models.append(el('div','Human review · Satellite'));
  if(!row.human_reviewed && row.motion_prediction){
   const reason={steady_linear_light:'steady linear light',variable_brightness:'brightness varied',flash:'flash',co_moving_lights:'lights moving together'}[row.motion_prediction.reason];
   models.append(el('div','Motion · '+pretty(row.motion_prediction.classification)+(reason?' · '+reason:'')+(row.motion_prediction.measurements?.scope==='review_box'?' (review box)':'')));
  }
  for(const [lane,name] of [['human','Stable'],['experimental','Experimental'],['hybrid','Hybrid'],['machine','Machine-only'],['rotation','Rotation']]){const result=row.model_classifications?.find(r=>r.lane===lane);const line=el('div');line.append(el('span',name),el('span',result?.state==='ready'?pretty(result.label):result?.state==='unavailable'?'Unavailable':'Pending'));line.title=result?.state==='ready'?`${result.version?.slice(0,12)} · anomaly score ${(result.anomaly_score*100).toFixed(1)}% · ${result.scope==='review_clip'?'measured clip motion':result.scope==='review_box'?'whole review box':result.scope==='detection_context'?'original detection and night context':'annotated crop'}`:'Waiting for HQ model scoring';if(result?.clip_motion){line.title+=' · clip anomaly score '+(100*result.clip_motion.anomaly_score).toFixed(1)+'%';if(Number.isFinite(result.clip_motion.satellite_score))line.title+=' · clip satellite score '+(100*result.clip_motion.satellite_score).toFixed(1)+'%';}models.append(line);}
  return models;
 }
 // A card owns the player only while someone is inspecting it.
 let activePreview=null;
 const previewSources=new WeakMap();
 const recentMotion=new Map();
 const previewVisibility=new IntersectionObserver(entries=>{
  for(const entry of entries)if(!entry.isIntersecting && entry.target===activePreview?.card)stopPreview();
 });
 function stopPreview(){
  if(!activePreview)return;
  const {card,controller,video,timer,deadline,status,resize}=activePreview;
  activePreview=null;
  clearTimeout(timer);clearTimeout(deadline);resize?.disconnect();controller.abort();previewVisibility.unobserve(card);
  if(video){video.pause();video.removeAttribute('src');video.load();video.remove();}
  status.remove();
 }
 async function motionSource(row,signal,useReview){
  const event=row.kind==='review'||row.kind==='detection';
  const id=row.video_id||row.id;
  if(!/^[a-f0-9]{32}$/.test(id))throw Error('No recording');
  const query=new URLSearchParams({id});
  const annotation=event && row.sample_id && row.sample_id!==id;
  if(event && !useReview && window.FIELD_PUBLIC_READ_ONLY!==true){
   const quick=new URLSearchParams(query);
   quick.set('inline','1');
   if(annotation)quick.set('sample',row.sample_id);
   try{
    const response=await fetch('/api/hover-motion?'+quick,{signal});
    if(response.ok){
     if(response.headers.get('Content-Type')==='video/mp4'){
      const time=Number(response.headers.get('X-Preview-Time'));
      const bounds=JSON.parse(response.headers.get('X-Preview-Bounds'));
      if(!Number.isFinite(time))throw Error('Frame unavailable');
      return {media:await response.blob(),time,bounds,quick:true};
     }
     const source=await response.json();
     if(source?.state==='busy')return {retryAfter:250};
     if(source && Number.isFinite(source.time))return {...source,quick:true};
    }
   }catch(error){if(signal.aborted)throw error;}
  }
  if(event && !annotation)query.set('playback','1');
  const response=await fetch((event?'/api/email-review?':'/api/tracks?')+query,{signal});
  if(!response.ok)throw Error('Recording unavailable');
  const info=await response.json();
  if(event){
   if(info.clip?.state==='preparing'||info.clip?.state==='waiting_for_post_roll')return null;
   if(info.clip?.state!=='ready')throw Error('Recording unavailable');
   const sample=annotation?info.annotations?.find(a=>a.sample_id===row.sample_id):null;
   const time=annotation?sample?.review_clip_time:info.clip.event_time;
   if(!Number.isFinite(time))throw Error('Frame unavailable');
   return {url:'/api/email-review/video?id='+id,time,bounds:sample?.bounds||info.event?.bounds};
  }
  const sample=info.annotations?.find(a=>a.id===row.sample_id);
  if(!Number.isFinite(sample?.time))throw Error('Frame unavailable');
  return {url:'/api/video?id='+id,time:sample.time,bounds:sample.bounds};
 }
 function framePreview(video,image,bounds){
  const w=video.videoWidth,h=video.videoHeight,vw=image.clientWidth,vh=image.clientHeight;
  if(!bounds||!w||!h||!vw||!vh)return;
  const [x,y,bw,bh]=Array.isArray(bounds)?bounds:[bounds.x*w,bounds.y*h,bounds.w*w,bounds.h*h];
  if(![x,y,bw,bh].every(Number.isFinite)||bw<=0||bh<=0)return;
  // Keep the labeled object and neighboring motion visible at the native aspect ratio.
  const scale=Math.max(Math.min(vw/Math.max(160,3*bw),vh/Math.max(160,3*bh)),Math.min(vw/w,vh/h));
  const offset=(extent,viewport,center)=>extent<=viewport?(viewport-extent)/2:Math.max(viewport-extent,Math.min(0,viewport/2-center));
  Object.assign(video.style,{width:w*scale+'px',height:h*scale+'px',
   left:offset(w*scale,vw,(x+bw/2)*scale)+'px',top:offset(h*scale,vh,(y+bh/2)*scale)+'px'});
 }
 function startPreview(card,image,row){
  if(activePreview?.card===card||document.hidden||card.closest('[inert]')||$('queueFrame').open)return;
  stopPreview();
  const status=el('span');status.className='motion-status';status.setAttribute('role','status');
  const state={card,status,controller:new AbortController(),video:null};
  activePreview=state;previewVisibility.observe(card);
  function fail(){
   if(activePreview!==state)return;
   clearTimeout(state.timer);clearTimeout(state.deadline);state.controller.abort();state.resize?.disconnect();
   if(state.video){const video=state.video;state.video=null;video.onerror=null;video.pause();video.removeAttribute('src');video.load();video.remove();}
   status.textContent='Motion preview unavailable';
  }
  async function loadMotion(){
   try{
    const source=recentMotion.get(card)||previewSources.get(card)||await motionSource(row,state.controller.signal,state.useReview);
    if(activePreview!==state)return;
    if(!source || source.retryAfter){state.timer=setTimeout(loadMotion,source?.retryAfter||1500);return;}
    if(source.media){
     if(source.media.size<=512*1024){
      recentMotion.delete(card);recentMotion.set(card,source);
      if(recentMotion.size>8)recentMotion.delete(recentMotion.keys().next().value);
     }
    }else if(!source.url.startsWith('/api/hover-motion/video?'))previewSources.set(card,source);
    const video=el('video');state.video=video;video.className='detection-motion';
    video.muted=true;video.defaultMuted=true;video.playsInline=true;video.preload='auto';
    video.setAttribute('aria-hidden','true');video.tabIndex=-1;video.disablePictureInPicture=true;
    let start=0,end=0;
    const play=()=>{if(activePreview===state && state.video===video)video.play().catch(()=>{if(state.video===video)fail();});};
    video.onloadedmetadata=()=>{
     if(activePreview!==state)return;
     if(!Number.isFinite(video.duration)||source.time>video.duration+.05){fail();return;}
     start=Math.max(0,source.time-1.5);end=Math.min(video.duration,source.time+1.5);
     framePreview(video,image,source.bounds);
     state.resize=new ResizeObserver(()=>framePreview(video,image,source.bounds));state.resize.observe(image);
     if(Math.abs(video.currentTime-start)>.025){video.onseeked=play;video.currentTime=start;}else play();
     video.requestVideoFrameCallback?.(reveal);
    };
    const reveal=()=>{
     if(activePreview!==state || state.video!==video || video.readyState<2 || video.seeking || end<=start)return;
     clearTimeout(state.deadline);status.textContent='';video.classList.add('playing');
    };
    video.onplaying=reveal;
    video.ontimeupdate=()=>{if(!video.paused)reveal();if(end>start && video.currentTime>=end && !video.seeking)video.currentTime=start;};
    video.onended=()=>{if(activePreview===state){video.currentTime=start;play();}};
    video.onerror=()=>{
     if(!source.quick || state.useReview){fail();return;}
     if(activePreview!==state || state.video!==video)return;
     // The short-lived native window may have been evicted between range reads.
     state.useReview=true;recentMotion.delete(card);previewSources.delete(card);state.resize?.disconnect();state.video=null;
     video.onerror=null;video.pause();video.removeAttribute('src');video.load();video.remove();
     void loadMotion();
    };
    if(source.media || source.url.startsWith('/api/hover-motion/video?')){
     // Keep a short preview together across seeks and server cache eviction.
     let media=source.media;
     if(!media){
      const response=await fetch(source.url,{signal:state.controller.signal});
      if(!response.ok){video.onerror();return;}
      media=await response.blob();
     }
     if(activePreview!==state || state.video!==video)return;
     const url=URL.createObjectURL(media);
     state.controller.signal.addEventListener('abort',()=>URL.revokeObjectURL(url),{once:true});
     image.append(video);video.src=url;
    }else{
     image.append(video);video.src=source.url+'#t='+Math.max(0,source.time-1.5);
    }
   }catch{if(!state.controller.signal.aborted)fail();}
  }
  state.timer=setTimeout(()=>{
   image.append(status);status.textContent='Loading motion…';
   state.deadline=setTimeout(fail,45000);void loadMotion();
  },70);
 }
 function bindPreview(card,image,row){
  const stop=()=>{if(activePreview?.card===card)stopPreview();};
  const hover=e=>{if(e.pointerType!=='touch' && activePreview?.card!==card)startPreview(card,image,row);};
  card.addEventListener('pointerenter',hover);
  card.addEventListener('pointermove',hover);
  card.addEventListener('pointerleave',e=>{if(e.pointerType!=='touch')stop();});
  card.addEventListener('focusin',e=>{if(e.target.matches(':focus-visible'))startPreview(card,image,row);});
  card.addEventListener('focusout',e=>{if(!card.contains(e.relatedTarget))stop();});
  image.addEventListener('click',()=>{if(!matchMedia('(any-hover:hover)').matches){if(card.classList.contains('controls-open'))startPreview(card,image,row);else stop();}});
 }
 function resumePreview(){
  if(document.hidden || activePreview || $('queueFrame').open)return;
  const hovered=matchMedia('(any-hover:hover)').matches && document.querySelector('.detection-card:hover');
  const card=hovered || document.querySelector('.detection-card :focus-visible')?.closest('.detection-card');
  const image=card?.querySelector('.detection-image'),row=card && rows.get(card.dataset.id);
  if(image && row)startPreview(card,image,row);
 }
 new MutationObserver(()=>{
  if(activePreview && !activePreview.card.isConnected){stopPreview();requestAnimationFrame(resumePreview);}
 }).observe($('detectionQueue'),{childList:true});
 document.addEventListener('visibilitychange',()=>{if(document.hidden)stopPreview();else requestAnimationFrame(resumePreview);});
 window.addEventListener('pagehide',stopPreview);
 window.addEventListener('pageshow',()=>requestAnimationFrame(resumePreview));
 window.addEventListener('focus',()=>requestAnimationFrame(resumePreview));
 function card(row){
  if(row.kind==='manual_recording')return manualCard(row);
  const n=el('article');n.className='detection-card';n.dataset.id=row.id;
  const grid=el('div');grid.className='category-grid';
  if(window.FIELD_PUBLIC_READ_ONLY!==true){
   const star=el('button');star.className='detection-star';star.type='button';
   function showStar(){star.textContent=row.starred?'★':'☆';star.setAttribute('aria-pressed',String(!!row.starred));star.setAttribute('aria-label',row.starred?'Unstar frame':'Star frame');star.title=row.starred?'Unstar frame':'Star frame';}
   showStar();star.onclick=async event=>{event.preventDefault();event.stopPropagation();if(starring.has(row.id)||saving(row.id)||deleting.has(row.id))return;const wanted=!row.starred;starring.add(row.id);selection();star.disabled=true;
    try{const result=await api('/api/objects/star',{id:row.id,starred:wanted});if(result.starred!==wanted)throw Error('Star change was not confirmed');row.starred=result.starred;showStar();if(!matches(row)){rows.delete(row.id);selected.delete(row.id);n.remove();renderCanvas();}notice(wanted?'Frame starred.':'Star removed.');}
    catch(error){notice('Star needs attention: '+error.message);}finally{starring.delete(row.id);star.disabled=false;selection();}
   };grid.append(star);
  }
  const image=el('button');image.className='detection-image';image.type='button';image.setAttribute('aria-label','Select '+pretty(window.REVIEW_FILTERS.classificationOf(row))+' object');thumbnail(image,row.image_url,pretty(window.REVIEW_FILTERS.classificationOf(row))+' detected object');image.onclick=e=>{select(row.id,e);n.classList.toggle('controls-open');};
  const actions=el('div');actions.className='category-actions';
  for(const label of ['anomalous','not_anomalous','satellite']){const b=el('button',pretty(label));b.type='button';b.setAttribute('aria-label','Label as '+pretty(label));b.onclick=()=>enqueue(row,label);grid.append(b);}
  const links=el('div');links.className='review-actions';if(window.FIELD_PUBLIC_READ_ONLY!==true)links.append(pinButton(row));const inspect=el('button','Inspect frame');inspect.onclick=()=>{stopPreview();$('queueFrameBox').hidden=true;$('queueFullFrame').onload=()=>{const b=row.frame_bounds,img=$('queueFullFrame'),box=$('queueFrameBox');if(!b)return;Object.assign(box.style,{left:(img.offsetLeft+b.x*img.clientWidth)+'px',top:(img.offsetTop+b.y*img.clientHeight)+'px',width:(b.w*img.clientWidth)+'px',height:(b.h*img.clientHeight)+'px'});box.hidden=false;};$('queueFullFrame').src=row.frame_url;$('queueVideoLink').hidden=!row.review_url;if(row.review_url)$('queueVideoLink').href=row.review_url;$('queueFrame').showModal();};links.append(inspect);
  if(row.review_url){const link=el('a','Review video');link.href=row.review_url;if(row.kind==='review'&&row.sample_id){const url=new URL(link.href);url.searchParams.set('sample',row.sample_id);link.href=url.href;}links.append(link);}
  const archive=/^https:\/\/archive\.org\/details\/[A-Za-z0-9_.-]+$/.test(row.archive_url||'')?el('a','View archived bundle'):null;
  if(archive){archive.href=row.archive_url;archive.target='_blank';archive.rel='noopener noreferrer';links.append(archive);}
  if(archive&&/^https:\/\/archive\.org\/compress\/[A-Za-z0-9_.-]+$/.test(row.archive_bundle_url||'')){const bundle=el('a','Download bundle');bundle.href=row.archive_bundle_url;links.append(bundle);}
  if(row.archive_bundle_updating){const bundle=el('button','Bundle updating…');bundle.disabled=true;bundle.dataset.bundleUpdating='true';links.append(bundle);}
  const omit=el('button','Omit data');omit.type='button';omit.title='Delete this object and its unshared local media';omit.onclick=async()=>{if(saving(row.id)||omit.disabled)return;deleting.add(row.id);omit.disabled=true;omit.textContent='Deleting…';n.querySelectorAll('button,input').forEach(b=>b.disabled=true);try{const result=await api('/api/objects/omit',{id:row.id});if(!result.deleted)throw Error('Deletion not confirmed');deletedIds.add(row.id);const queued=pending.get(row.id);if(queued){forget(prefix+queued.body.request_id);if(queued.legacyKey)forget(queued.legacyKey);pending.delete(row.id);}rows.delete(row.id);selected.delete(row.id);n.remove();selection();notice(result.cleanup_pending?'Object deleted; shared recording cleanup is pending.':'Object and unshared media deleted.');for(const [key]of views){const included=key==='all'||(key==='human_reviewed_anomalous'?row.human_reviewed&&row.label==='anomalous':key==='human_reviewed'?row.human_reviewed:key==='needs_review'?(!row.human_reviewed&&row.label==='anomalous'):row.label===key);if(included&&Number.isFinite(tabCounts[key]))tabCounts[key]=Math.max(0,tabCounts[key]-1);}renderTabs();renderCanvas();}catch(e){omit.textContent='Omit data';notice('Delete needs attention: '+e.message);}finally{deleting.delete(row.id);selection();}};if(window.FIELD_PUBLIC_READ_ONLY!==true)links.append(omit);
  const error=el('p');error.className='queue-error';error.setAttribute('role','status');
  if(pending.get(row.id)?.failed)error.textContent='Save needs attention: '+pending.get(row.id).error+'. Choose a label to retry.';
  actions.append(grid,links,error);const box=el('input');box.type='checkbox';box.className='frame-select';box.setAttribute('aria-label','Select object for bulk classification');box.onclick=e=>{e.stopPropagation();select(row.id,e);};
  n.addEventListener('click',e=>{if(e.shiftKey&&!e.target.closest('a,input,.detection-star')){e.preventDefault();e.stopImmediatePropagation();select(row.id,e);}},true);
  const models=modelResults(row);
  grid.append(box);
  const footer=el('div');footer.className='detection-footer';footer.append(models,actions);
  n.append(image,footer);bindPreview(n,image,row);showPinMark(n,row.pinned_at);return n;
 }
 const tabButtons=new Map(),tabCounts={};let completeCounts=false;
 function renderTabs(counts,indexing=false,filters,sources){
  if(counts&&!indexing){for(const [key]of views)if(Number.isFinite(counts[key]))tabCounts[key]=counts[key];completeCounts=true;}
  window.REVIEW_FILTERS.render(filters,indexing,sources,counts);
 }
 window.addEventListener('review-filter-change',event=>{view=window.REVIEW_FILTERS.view();dismissed.clear();const completion=reset();if(event.detail)event.detail.completion=completion;});

 let refreshFailed=false;
 let pollingScores=false;
 async function refreshVisibleScores(){
  if(pollingScores||document.hidden)return;
  const cards=[];
  for(const node of $('detectionQueue').children){
   const row=rows.get(node.dataset.id);
   if(!row||row.kind==='manual_recording'||row.model_classifications?.every(v=>v.state!=='pending'))continue;
   const rect=node.getBoundingClientRect();
   if(rect.bottom>0&&rect.top<innerHeight)cards.push([node,row]);
   if(cards.length===40)break;
  }
  if(!cards.length)return;
  pollingScores=true;
  try{
   const query=new URLSearchParams(cards.map(([,row])=>['score_id',row.id]));
   const results=await api('/api/objects?'+query);
   for(const [node,row] of cards){
    const scores=results[row.id];
    if(!scores||!node.isConnected||rows.get(row.id)!==row)continue;
    row.model_classifications=scores;
    node.querySelector('.object-model-results')?.replaceWith(modelResults(row));
   }
  }catch{/* Retry on the next poll while the cards remain visible. */}
  finally{pollingScores=false;}
 }
 setInterval(refreshVisibleScores,5000);
 function setPageLoading(active){
  loading=active;
  const button=$('moreDetections');
  button.hidden=button.disabled=active||!cursor||!more;
 }
 async function refresh(countsOnly=false){
  if(replacingPage)return load();
  if(loading)return;setPageLoading(true);const rev=version;
  try{
   const data=await api('/api/objects?interactive=1&'+window.REVIEW_FILTERS.query(''));if(rev!==version)return;
   refreshFailed=false;renderCanvas(libraryStatus(data));renderTabs(data.counts,(data.counts_indexing??data.indexing)||data.ready===false,data.filter_counts,data.source_counts);
   if(countsOnly)return;
   for(const row of data.items){const node=[...$('detectionQueue').children].find(n=>n.dataset.id===row.id);if(node?.querySelector('.object-model-results')&&JSON.stringify(rows.get(row.id)?.model_classifications)!==JSON.stringify(row.model_classifications)){node.querySelector('.object-model-results').replaceWith(modelResults(row));if(rows.has(row.id))rows.get(row.id).model_classifications=row.model_classifications;}}
   // An incomplete index is not evidence that existing cards disappeared.
   if(data.ready===false||selected.size||deleting.size||starring.size||$('queueFrame').open||(document.querySelector('.controls-open')||(matchMedia('(hover:hover)').matches&&document.querySelector('.detection-card:hover')))||[...$('detectionQueue').querySelectorAll('video')].some(v=>!v.paused))return;
   const items=data.items.filter(row=>!deletedIds.has(row.id)&&!saving(row.id)&&!dismissed.has(row.id)),wanted=new Set(items.map(row=>row.id)),grid=$('detectionQueue'),nodes=new Map([...grid.children].map(node=>[node.dataset.id,node]));
   if(pending.size||data.indexing||rows.size>100){for(const row of [...items].reverse())if(!rows.has(row.id)){rows.set(row.id,row);grid.prepend(card(row));}renderCanvas();selection();return;}
   for(const [id,node]of nodes)if(!wanted.has(id)){node.remove();rows.delete(id);}
   for(const [index,row]of items.entries()){
    let node=nodes.get(row.id);
    if(!node||JSON.stringify(rows.get(row.id))!==JSON.stringify(row)){const replacement=card(row);if(node)node.replaceWith(replacement);node=replacement;}
    if(grid.children[index]!==node)grid.insertBefore(node,grid.children[index]||null);
   }
   rows.clear();for(const row of items)rows.set(row.id,row);
   cursor=data.next_cursor||'';more=!!cursor;renderCanvas();selection();
  }catch(e){if(rev===version){renderCanvas(e.message);refreshFailed=true;}}finally{if(rev===version)setPageLoading(false);}
 }
 let replacingPage=false;
 async function reset(){window.REVIEW_FILTERS.showClips([]);version++;loading=false;cursor='';more=true;renderCanvas('Loading detections…');replacingPage=true;$('detectionQueue').inert=true;selected.clear();anchor=null;renderTabs(undefined,true);selection();await load();}
 async function load(){if(loading||!more)return;setPageLoading(true);const rev=version;
  try{const data=await api('/api/objects?interactive=1&'+window.REVIEW_FILTERS.query(cursor));if(rev!==version)return;window.REVIEW_FILTERS.showClips(data.capture_clips||[]);if(replacingPage&&data.ready===false&&!data.items.length){
    renderCanvas(libraryStatus(data));setTimeout(()=>{if(rev===version&&replacingPage)load();},2000);return;
   }
   cursor=data.next_cursor||'';more=!!cursor;renderTabs(data.counts,(data.counts_indexing??data.indexing)||data.ready===false,data.filter_counts,data.source_counts);
   if(replacingPage){
    const visible=data.items.filter(row=>!deletedIds.has(row.id)&&!saving(row.id)&&!dismissed.has(row.id));
    const cards=visible.map(card);
    $('detectionQueue').replaceChildren(...cards);rows.clear();for(const row of visible)rows.set(row.id,row);
    replacingPage=false;$('detectionQueue').inert=false;
   }else for(const row of data.items)if(!rows.has(row.id)&&!deletedIds.has(row.id)&&!saving(row.id)&&!dismissed.has(row.id)){rows.set(row.id,row);$('detectionQueue').append(card(row));}
   renderCanvas(libraryStatus(data));if(data.ready===false&&data.indexing)setTimeout(()=>{if(rev===version)refresh();},2000);for(const item of pending.values())if(item.failed)restore(item);selection();if(!rows.size&&more)setTimeout(load,0);
  }catch(e){if(rev===version){renderCanvas(e.message);if(more){clearTimeout(refillTimer);if(rows.size&&!replacingPage)refillTimer=setTimeout(refillVisible,2000);else{renderCanvas('Retrying detections…');refillTimer=setTimeout(()=>{if(rev===version&&(replacingPage||!rows.size)&&!document.hidden)load();},2000);}}}}finally{if(rev===version)setPageLoading(false);}
 }
 function enqueue(row,label,bulk=false){if(saving(row.id)||deleting.has(row.id))return;const previous=pending.get(row.id);const item={row,body:{id:row.id,label,queued_at:Date.now()/1000,request_id:Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('')}};
  persist(item);
  if(previous){forget(prefix+previous.body.request_id);if(previous.legacyKey)forget(previous.legacyKey);}pending.set(row.id,item);dismissed.add(row.id);selected.delete(row.id);rows.delete(row.id);[...$('detectionQueue').children].find(n=>n.dataset.id===row.id)?.remove();renderCanvas();progress();if(!bulk){selection();drain();}
 }
 let checkingReceipts=false;
 async function reconcileMissing(){
  if(checkingReceipts||!token)return;
  const items=[...pending.values()].filter(item=>missingCropFailure(item.error));
  if(!items.length)return;
  checkingReceipts=true;
  let saved=0,removed=0;
  try{
   for(let start=0;start<items.length;start+=50){
    const batch=items.slice(start,start+50).filter(item=>pending.get(item.row.id)===item);
    if(!batch.length)continue;
    const {results}=await api('/api/objects/label-receipts',{items:batch.map(item=>item.body)});
    for(const result of results){
     const item=pending.get(result.id);
     if(!item||item.body.request_id!==result.request_id||(!result.saved&&!result.discarded))continue;
     forget(prefix+result.request_id);if(item.legacyKey)forget(item.legacyKey);
     pending.delete(result.id);dismissed.add(result.id);selected.delete(result.id);
     if(result.discarded){deletedIds.add(result.id);removed++;}else{saved++;}
     rows.delete(result.id);[...$('detectionQueue').children].find(n=>n.dataset.id===result.id)?.remove();
    }
    if(pending.size)progress();
   }
  }catch{/* Durable requests remain available for the next receipt check. */}
  finally{
   checkingReceipts=false;
   if(saved||removed){selection();if(!pending.size)notice([saved?saved+' labels confirmed':'',removed?removed+' unavailable frames removed':''].filter(Boolean).join(' · '));}
  }
 }
 setInterval(reconcileMissing,60000);
 // A batch may still be indexing later labels after earlier receipts are durable.
 let activeSaveBatch=[],readingActiveReceipts=false;
 async function confirmActiveReceipts(){
  if(readingActiveReceipts||!token)return;
  const items=activeSaveBatch.filter(([id,item])=>pending.get(id)===item);
  if(!items.length)return;
  readingActiveReceipts=true;
  try{
   const response=await api('/api/objects/label-receipts',{items:items.map(([,item])=>item.body)});
   let count=0;
   for(const result of response.results||[]){
    const item=pending.get(result.id);
    if(!result.saved||!item||item.body.request_id!==result.request_id)continue;
    forget(prefix+result.request_id);if(item.legacyKey)forget(item.legacyKey);
    pending.delete(result.id);dismissed.add(result.id);selected.delete(result.id);count++;
   }
   if(count){progress();selection();if(!pending.size)notice(count+' reviewed '+(count===1?'frame confirmed':'frames confirmed'));}
  }catch{/* Keep the original requests queued until the server confirms them. */}
  finally{readingActiveReceipts=false;}
 }
 setInterval(confirmActiveReceipts,3000);
 async function drain(){if(draining||!token)return;draining=true;let saved=0,discarded=0,failures=0;
  try{const work=[...pending].filter(([,item])=>!item.failed&&(!item.retryAt||item.retryAt<=Date.now()));for(let offset=0;offset<work.length;offset+=50){const batch=work.slice(offset,offset+50).filter(([id,item])=>pending.get(id)===item);if(!batch.length)continue;let results;
   activeSaveBatch=batch;
   try{const response=await api('/api/objects/labels',{items:batch.map(([,item])=>item.body)});results=new Map((response.results||[]).map(r=>[r.request_id,r]));}
   catch(e){
    const storageFull=e.status===507||storageFailure(e.message);
    if(storageFull||databaseBusy(e.message)){
     for(const [id,item] of batch)if(pending.get(id)===item)retrySave(item,e.message,storageFull?30000:5000);
    }else if(e.status===403){try{token=(await api('/api/labeled-frames/token')).token;}catch{}}else if(e.status>=400&&e.status<500&&![408,429].includes(e.status)){for(const [id,item]of batch)if(pending.get(id)===item)fail(item,e.message);}failures++;break;}
   for(const [id,item]of batch){if(pending.get(id)!==item)continue;const result=results.get(item.body.request_id);
    if(result?.discarded){forget(prefix+item.body.request_id);if(item.legacyKey)forget(item.legacyKey);pending.delete(id);rows.delete(id);selected.delete(id);deletedIds.add(id);[...$('detectionQueue').children].find(n=>n.dataset.id===id)?.remove();discarded++;continue;}
    if(!result?.saved){failures++;if(missingCropFailure(result?.error)){retrySave(item,result.error,300000);continue;}if(result?.retryable||databaseBusy(result?.error)||storageFailure(result?.error)){retrySave(item,result?.error);continue;}item.attempts=(item.attempts||0)+1;if(item.attempts>=3)fail(item,result?.error||'Save was not confirmed');continue;}
    forget(prefix+item.body.request_id);if(item.legacyKey)forget(item.legacyKey);pending.delete(id);dismissed.add(id);saved++;
    const row=rows.get(id);if(row){row.label=result.label;row.object_type=item.body.label==='satellite'?'satellite':null;row.human_reviewed=true;const old=[...$('detectionQueue').children].find(n=>n.dataset.id===id);if(matches(row)){old?.replaceWith(card(row));}else{old?.remove();rows.delete(id);}}selected.delete(id);
   }
   progress();selection();
  }}finally{activeSaveBatch=[];draining=false;selection();if(pending.size)progress();else if(saved||discarded)notice([saved?saved+' object'+(saved===1?'':'s')+' reviewed':'',discarded?discarded+' unavailable or cleared detections removed':''].filter(Boolean).join(' · '));if(rows.size<12&&more)await load();}
 }
 for(const label of ['anomalous','not_anomalous','satellite']){const b=el('button',pretty(label));b.onclick=()=>{for(const id of [...selected])enqueue(rows.get(id),label,true);selection();drain();};$('bulkCategories').append(b);}
 new ResizeObserver(()=>requestAnimationFrame(()=>{
  const height=$('bulkReview').getBoundingClientRect().height+'px';
  if(document.documentElement.style.getPropertyValue('--bulk-review-height')!==height)document.documentElement.style.setProperty('--bulk-review-height',height);
 })).observe($('bulkReview'));
 $('selectAll').onclick=()=>{for(const id of rows.keys())if(!saving(id))selected.add(id);selection();};$('clearSelection').onclick=()=>{selected.clear();anchor=null;selection();};
 $('moreDetections').onclick=load;$('closeQueueFrame').onclick=()=>$('queueFrame').close();
 document.addEventListener('keydown',e=>{
  if(replacingPage||e.defaultPrevented||e.repeat||e.isComposing||e.ctrlKey||e.metaKey||e.altKey||window.FIELD_PUBLIC_READ_ONLY===true)return;
  if(e.target.closest?.('textarea,select,input:not([type="checkbox"]):not([type="radio"]):not([type="button"]),[contenteditable]:not([contenteditable="false"]),[role="textbox"]')||document.querySelector('dialog[open]')||[...document.querySelectorAll('[aria-modal="true"]')].some(n=>n.getClientRects().length))return;
  if(e.key==='Escape'){selected.clear();selection();return;}
  const label=({a:'anomalous',n:'not_anomalous',s:'satellite'})[e.key.toLowerCase()];
  if(!label)return;
  const grid=$('detectionQueue');
  const target=e.target.closest?.('.detection-card')||(matchMedia('(hover:hover)').matches&&grid.querySelector('.detection-card:hover'));
  const ids=selected.size?[...selected]:target?[target.dataset.id]:[];
  const active=ids.map(id=>rows.get(id)).filter(row=>row&&row.kind!=='video'&&row.kind!=='manual_recording'&&!saving(row.id)&&!deleting.has(row.id));
  if(!active.length)return;
  e.preventDefault();
  const current=active.length===1&&[...grid.children].find(n=>n.dataset.id===active[0].id);
  const next=current&&(current.nextElementSibling||current.previousElementSibling);
  for(const row of active)enqueue(row,label,true);
  selection();if(next?.isConnected)next.querySelector('.detection-image')?.focus({preventScroll:true});
  void drain();
 });
 try{const keys=Array.from({length:localStorage.length},(_,i)=>localStorage.key(i));for(const k of keys){if(k?.startsWith(prefix)||k?.startsWith('field-station.pending-label.')){try{const item=JSON.parse(localStorage.getItem(k));if(!item.row?.id||!item.body?.request_id||item.row.kind==='video')continue;if(!k.startsWith(prefix))item.legacyKey=k;if(item.failed&&(databaseBusy(item.error)||storageFailure(item.error)||missingCropFailure(item.error)||item.saveRepairRevision!=='20261121-backlog-reconcile')){item.saveRepairRevision='20261121-backlog-reconcile';retrySave(item,item.error,0);}persist(item);pending.set(item.row.id,item);}catch{notice('A retained review could not be read. Other labels will still save.');}}}}catch{notice('Browser storage unavailable; keep this page open until saves are confirmed.');}
 window.fieldReviewHasPending=()=>pending.size>0;
 window.addEventListener('station-backlog-cleared',()=>{for(const item of pending.values())if(item.failed)retrySave(item,item.error,0);void reset();void drain();});
 window.addEventListener('online',drain);window.addEventListener('station-reconnected',e=>{token=e.detail.token;drain();});
 let renewingReviewLease=false;
 async function renewReviewLease(){
  if(!token||renewingReviewLease||window.FIELD_PUBLIC_READ_ONLY===true)return;
  const ids=[...new Set([...rows.keys(),...pending.keys()])].filter(id=>/^[a-f0-9]{32}$/.test(id));
  if(!ids.length)return;renewingReviewLease=true;
  try{for(let offset=0;offset<ids.length;offset+=10000){
   const result=await api('/api/objects/lease',{ids:ids.slice(offset,offset+10000)});
   for(const id of result.omitted||[]){const item=pending.get(id);if(item){forget(prefix+item.body.request_id);if(item.legacyKey)forget(item.legacyKey);pending.delete(id);}rows.delete(id);selected.delete(id);deletedIds.add(id);[...$('detectionQueue').children].find(n=>n.dataset.id===id)?.remove();}
   if(result.omitted?.length){selection();if(pending.size)progress();else notice('Omitted detections removed. No labels waiting for confirmation.');}
  }}catch{}finally{renewingReviewLease=false;}
 }
 // Protect the whole loaded page, including off-screen selections and unsaved labels.
 setInterval(renewReviewLease,60000);
 document.addEventListener('visibilitychange',()=>{if(!document.hidden)void renewReviewLease();});
 window.addEventListener('online',renewReviewLease);
 setInterval(()=>{if(pending.size)drain();},5000);
 // Refresh only when idle; never replace a selection or open inspection.
 function refreshWhenIdle(){if(!document.hidden&&!loading)refresh(selected.size>0||deleting.size>0||starring.size>0||$('queueFrame').open||window.scrollY>=150||!!(document.querySelector('.controls-open')||(matchMedia('(hover:hover)').matches&&document.querySelector('.detection-card:hover'))));}
 setInterval(refreshWhenIdle,8000);document.addEventListener('visibilitychange',refreshWhenIdle);
 let refillTimer;
 function refillVisible(){
  clearTimeout(refillTimer);
  const button=$('moreDetections');
  if(document.hidden||!more||!rows.size||button.hidden||button.getBoundingClientRect().top>innerHeight+2400)return;
  if(loading){refillTimer=setTimeout(refillVisible,250);return;}
  void load();
 }
 new IntersectionObserver(refillVisible,{rootMargin:'2400px'}).observe($('moreDetections'));
 void reset();
 function initializeToken(){api('/api/labeled-frames/token').then(async d=>{const cutoff=d.pending_reset?.epoch||0;let discarded=0;for(const [id,item] of pending){if(cutoff&&(!item.body.queued_at||item.body.queued_at<=cutoff)){forget(prefix+item.body.request_id);if(item.legacyKey)forget(item.legacyKey);pending.delete(id);discarded++;}}token=d.token;void renewReviewLease();void reconcileMissing();progress();if(discarded)notice(discarded+' pending labels discarded as requested');await drain();}).catch(e=>{notice(e.message);setTimeout(initializeToken,3000);});}
 initializeToken();
})();
