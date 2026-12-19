'use strict';

// Share in-flight telemetry reads among widgets. Never cache mutations or credentials.
const stationTelemetry = (() => {
 const pending = new Map();
 function read(path) {
  if (!pending.has(path)) {
   const timeout = window.FIELD_PUBLIC_READ_ONLY === true ? 45000 : 8000;
   const request = fetch(path, {cache:'no-store', priority:path==='/api/live/session'?'high':'auto', signal:AbortSignal.timeout(timeout)})
    .then(response => {
     if (!response.ok) throw Error('Telemetry unavailable');
     return response.json();
    }).finally(() => pending.delete(path));
   pending.set(path, request);
  }
  return pending.get(path);
 }
 return {read};
})();
window.stationTelemetry = stationTelemetry;

// Schedule the next poll after completion so a slow response cannot queue more work.
function pollWhileVisible(task, interval, onReconnect = false) {
 let timer, active = false, wakePending = false;
 async function run() {
  clearTimeout(timer);
  if (document.hidden) return;
  if (active) { wakePending = true; return; }
  active = true;
  try { await task(); }
  finally {
   active = false;
   if (!document.hidden) timer = setTimeout(run, wakePending ? 0 : interval);
   wakePending = false;
  }
 }
 document.addEventListener('visibilitychange', () => {
  clearTimeout(timer);
  if (!document.hidden) void run();
 });
 if (onReconnect) window.addEventListener('station-reconnected', run);
 void run();
}

(()=>{
 const titles={'/models':'Model tuning','/test-model':'Test model','/metrics':'Metrics','/label-videos':'Review detections','/tracks':'Labeled objects','/labels':'Labeled objects','/events':'Recent events','/training':'Training history','/email-review':'Review detection'};
 const root=location.pathname==='/';const old=document.querySelector('header.app-controls');
 const header=document.createElement('header');header.className='app-controls station-header';header.setAttribute('aria-label','Field Station');
 const button=document.getElementById('menuToggle')||document.createElement('button');button.id='menuToggle';button.className='station-menu-button';button.type='button';button.setAttribute('aria-label','Open navigation');button.setAttribute('aria-expanded','false');button.setAttribute('aria-controls','mainNav');button.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16"/></svg>';
 const brand=document.createElement('a');brand.className='station-brand';brand.href='/';brand.textContent='Field Station';
 let favicon=document.querySelector('link[rel=icon]');if(!favicon){favicon=document.createElement('link');favicon.rel='icon';document.head.append(favicon);}favicon.href='/favicon.png?v=exception-1';
 const modelHash=document.createElement('small');modelHash.className='station-model-hash';modelHash.textContent='Checking model…';brand.append(modelHash);let confirmedModelHash='',modelConfirmedAt=null,modelUnavailableSince=null;
 function showModelStatus(hash,state){if(window.FIELD_PUBLIC_SNAPSHOT){if(hash)confirmedModelHash=hash;modelHash.textContent=(confirmedModelHash?confirmedModelHash.slice(0,12):'Model unavailable')+' · at snapshot';modelHash.title='Last confirmed model reported in this saved snapshot.';return;}if(hash)confirmedModelHash=hash;modelHash.textContent=(confirmedModelHash?confirmedModelHash.slice(0,12):'Model')+(state==='live'?'':state==='error'?' · runtime error':' · status delayed');modelHash.title=state==='live'?confirmedModelHash:(confirmedModelHash?'Last confirmed model: '+confirmedModelHash+'. ':'')+(state==='error'?'Recognition reported an error.':'Waiting for a fresh runtime status.');}
 async function refreshModelHash(){
  if(document.hidden)return;
  let data;
  try{data=await stationTelemetry.read('/api/live/status');}catch{}
  if(data?.model_runtime_error){modelConfirmedAt=null;modelUnavailableSince=null;showModelStatus(data.last_confirmed_model_hash,'error');return;}
  if(data?.active_model_hash){
   modelConfirmedAt=Date.now();modelUnavailableSince=null;showModelStatus(data.active_model_hash,'live');return;
  }
  if(modelUnavailableSince===null)modelUnavailableSince=Date.now();
  if(Date.now()-(modelConfirmedAt??modelUnavailableSince)>=30000)showModelStatus(data?.last_confirmed_model_hash,'delayed');
 }

 pollWhileVisible(refreshModelHash,10000);
 const title=document.createElement('span');title.className='station-page-title';title.textContent=titles[location.pathname]||({label:'Review detections',test:'Test model'}[new URLSearchParams(location.search).get('view')]||'Camera feed');
 const nav=document.getElementById('mainNav')||document.createElement('nav');nav.id='mainNav';nav.setAttribute('aria-label','Main navigation');nav.hidden=true;
 if(!root){for(const [name,url]of [['Camera feed','/'],['Review detections','/label-videos'],['Model tuning','/models'],['Metrics','/metrics']]){const a=document.createElement('a');a.href=url;a.textContent=name;if(url===location.pathname||(url==='/tracks'&&location.pathname==='/labels'))a.setAttribute('aria-current','page');nav.append(a);}}
 if(root){const modelButton=document.getElementById('testTab');if(modelButton){modelButton.textContent='Model tuning';modelButton.onclick=()=>{location.href='/models'};}for(const oldLink of nav.querySelectorAll('a[href="/metrics"],a[href="/training"]'))oldLink.remove();}
 if(root){for(const name of ['Camera feed','Review detections','Model tuning']){const el=[...nav.children].find(e=>e.textContent===name);if(el)nav.append(el);}}
 if(root){const metrics=document.createElement('a');metrics.href='/metrics';metrics.textContent='Metrics';nav.append(metrics);}
 header.append(button,brand,title,nav);
 for(const id of ['infoToggle','infoPanel']){const el=document.getElementById(id);if(el)header.append(el);}
 if(old)old.remove();document.body.prepend(header);document.body.classList.add('has-station-header');
 function close(focus=false){nav.hidden=true;button.setAttribute('aria-expanded','false');if(focus)button.focus();}
 if(!root){button.onclick=()=>{const open=nav.hidden;nav.hidden=!open;button.setAttribute('aria-expanded',String(open));if(open)nav.querySelector('a')?.focus();};document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!nav.hidden)close(true);});}
 document.addEventListener('click',e=>{if(!header.contains(e.target))close();});
 nav.addEventListener('keydown',e=>{const links=[...nav.querySelectorAll('a,button')];if(!['ArrowDown','ArrowUp','Home','End'].includes(e.key))return;e.preventDefault();const i=links.indexOf(document.activeElement);links[e.key==='Home'?0:e.key==='End'?links.length-1:(i+(e.key==='ArrowUp'?-1:1)+links.length)%links.length]?.focus();});
 window.addEventListener('station-view',e=>{const mode=e.detail;title.textContent={live:'Camera feed',label:'Review detections',test:'Test model'}[mode]||'Camera feed';for(const [id,value]of [['liveTab','live'],['labelTab','label'],['testTab','test']]){const el=document.getElementById(id);if(mode===value)el.setAttribute('aria-current','page');else el.removeAttribute('aria-current');}const url=new URL(location.href);if(mode==='live')url.searchParams.delete('view');else url.searchParams.set('view',mode);history.replaceState(null,'',url);});
 if(location.pathname==='/training'&&!document.querySelector('main.training-history')){
  const main=document.createElement('main');main.className='station-training-page';for(const el of [...document.body.childNodes])if(el!==header&&!(el.nodeType===1&&['SCRIPT','STYLE','LINK'].includes(el.tagName)))main.append(el);document.body.append(main);
 }
})();
// Compact camera controls use the same status and recording input after rotation.
(()=>{
 if(!document.getElementById('liveViewer'))return;
 const compact=matchMedia('(max-width: 767px), (orientation: landscape) and (pointer: coarse) and (max-height: 540px)');
 const layout=()=>document.body.classList.toggle('compact-camera',compact.matches);
 layout();
 compact.addEventListener('change',layout);
})();

// One notification region for connection, review, and training messages.
(()=>{
 const region=document.createElement('div');region.id='stationNotifications';region.setAttribute('aria-label','Notifications');document.body.append(region);
 function mount(node){node.classList.add('station-notification');region.append(node);return node;}
 function set(key,text,error=false){let node=document.getElementById(key);if(!node){node=document.createElement('div');node.id=key;node.setAttribute('role','status');mount(node);}node.textContent=text;node.classList.toggle('error',error);node.hidden=!text;return node;}
 function clear(key){const node=document.getElementById(key);if(node)node.hidden=true;}
 window.stationNotifications={mount,set,clear};
 for(const id of ['notice','queueToast']){const node=document.getElementById(id);if(node)mount(node);}
 const prior=document.getElementById('notice');if(prior?.textContent.startsWith('Connection')){set('stationConnectionNotice','Connection is slow. Waiting for the station…',true);prior.textContent='';}
})();
// Preserve the review document, playback and drafts during service recovery.
(()=>{
 let instance, failures = 0, renew = false, renewing = false, generation = 0;
 let delayedChecks = 0, visibilityVersion = 0;
 document.addEventListener('visibilitychange', () => { visibilityVersion++; delayedChecks = 0; });
 const notices = window.stationNotifications;
 const timeout = window.FIELD_PUBLIC_READ_ONLY === true ? 45000 : 20000;
 function warning(message) { notices.set('stationConnectionNotice', message, true); }
 async function restoreAccess() {
  if (renewing) return;
  renewing = true;
  const version = generation;
  try {
   let token;
   if (window.FIELD_PUBLIC_READ_ONLY !== true) {
    const response = await fetch('/api/labeled-frames/token', {cache:'no-store', signal:AbortSignal.timeout(timeout)});
    if (!response.ok) throw Error();
    token = (await response.json()).token;
    if (!token) throw Error();
   }
   if (version !== generation) return;
   renew = false;
   notices.clear('stationReviewAccessNotice');
   window.dispatchEvent(new CustomEvent('station-reconnected', {detail:{token}}));
  } catch {
   if (version === generation && failures === 0 && !document.hidden) notices.set('stationReviewAccessNotice', 'Renewing review access… Your selections are kept.', true);
  } finally { renewing = false; }
 }
 async function poll() {
  const view = visibilityVersion;
  let state;
  try {
   const response = await fetch('/api/service-status', {cache:'no-store', priority:'high', signal:AbortSignal.timeout(timeout)});
   if (response.ok) state = await response.json();
  } catch {
   if (document.hidden || view !== visibilityVersion) return;
   delayedChecks = 0;
   if (!instance) renew = true;
   if (++failures === 2) generation++;
   notices.clear('stationReviewAccessNotice');
   if (failures >= 2) warning('Reconnecting to the station…');
   return;
  }
  if (document.hidden || view !== visibilityVersion) return;
  const wasDisconnected = failures >= 2;
  failures = 0;
  if (!state?.available) {
   const cleanup = state?.phase === 'cleanup';
   // A single slow upstream probe is common during an otherwise healthy session.
   if (!instance || cleanup) renew = true;
   generation++;
   notices.clear('stationReviewAccessNotice');
   if (cleanup) warning('Backlog cleanup is in progress. Waiting for the station…');
   else if (++delayedChecks >= 2 || wasDisconnected) warning('Station reachable. Waiting for the review service…');
   else notices.clear('stationConnectionNotice');
   if (cleanup) delayedChecks = 1;
   return;
  }
  delayedChecks = 0;
  notices.clear('stationConnectionNotice');
  if (instance && instance !== state.instance) { generation++; renew = true; }
  instance = state.instance;
  if (renew) void restoreAccess();
 }
 pollWhileVisible(poll, 7500);
})();

// Manual requests share the scheduled trainer and its model validation gates.
(()=>{
 if(!['/label-videos','/models','/metrics'].includes(location.pathname)||window.FIELD_PUBLIC_READ_ONLY===true)return;
 const button=document.createElement('button');button.type='button';button.id='trainNow';button.className='station-train-button';button.textContent='Train now';button.disabled=true;
 document.querySelector('.station-header').append(button);
 const notice=document.createElement('div');notice.className='station-training-notice';notice.setAttribute('role','status');notice.hidden=true;window.stationNotifications.mount(notice);
 let submitting=false,watching=false;
 const labels={cascade_stalled:'Comparison stalled',cascade_training:'Training cycle…',cascade_evaluating:'Comparing…',queued:'Queued…',starting:'Starting…',snapshot:'Preparing…',building:'Preparing…',training:'Training…',refining_class_corrections:'Refining…',evaluating:'Validating…',activation_pending:'Retrying deployment…',activating:'Deploying…'};
 const messages={waiting_for_data:'Training could not start because independent training or validation data is missing.',not_promoted:'Training finished. The earlier model was kept because this run did not meet its release checks. Your labels are saved.',validated_no_improvement:'Training finished without a validated improvement. Your labels are saved and the current model remains active.',refining_class_corrections:'Checking class corrections.',queued:'Training queued. The trainer checks for requests every minute.',starting:'Training is starting.',snapshot:'Collecting human-reviewed labels.',building:'Preparing the training dataset.',training:'Training a model with your labels.',evaluating:'Checking the new model before release.',activation_pending:'Model trained. Activation needs attention and will retry automatically.',activating:'Deploying the validated model.',deployed:'The new model is live.',validated_unchanged:'Training validated. The active model already uses these labels.',rejected:'The new model did not pass validation. The current model remains active.',superseded:'Labels changed during training. A fresh run is needed.',error:'Training could not finish. See Model tuning for details.',rolled_back:'The new model was rolled back. The previous model remains active.'};
 function render(state){button.disabled=submitting||state.busy;button.textContent=state.busy?(labels[state.phase]||'Training…'):'Train now';if(watching||state.phase==='cascade_partial'||(state.busy&&state.phase.startsWith("cascade"))){notice.hidden=false;notice.textContent=(['building','cascade_training','cascade_evaluating','cascade_stalled','cascade_complete','cascade_partial'].includes(state.phase)&&state.reason?state.reason:messages[state.phase])||(state.busy?'Training is running.':'Training finished. See Model tuning for details.');}}
 async function poll(){try{const r=await fetch('/api/training-control',{cache:'no-store',signal:AbortSignal.timeout(8000)});if(!r.ok)throw Error();render(await r.json());}catch{button.disabled=true;button.textContent='Train now';button.title='Waiting for the training service';}}
 button.onclick=async()=>{if(button.disabled)return;submitting=true;button.disabled=true;button.textContent='Queuing…';watching=true;try{const auth=await fetch('/api/labeled-frames/token',{cache:'no-store'});if(!auth.ok)throw Error();const {token}=await auth.json();const r=await fetch('/api/training-control/start',{method:'POST',headers:{'Content-Type':'application/json','X-Lab-Token':token},body:JSON.stringify({ranking_measure:(()=>{try{return localStorage.getItem('model-ranking-measure')||'false_positive_rate'}catch{return 'false_positive_rate'}})()})});if(!r.ok)throw Error();submitting=false;render(await r.json());}catch{submitting=false;notice.hidden=false;notice.textContent='Could not confirm the training request. Checking its status…';await poll();}};
 pollWhileVisible(poll,5000,true);
})();

// Clear analysis and review backlogs from Review detections only.
(()=>{
 if(!['/label-videos','/models','/metrics'].includes(location.pathname)||window.FIELD_PUBLIC_READ_ONLY===true)return;
 const button=document.createElement('button');button.id='clearBacklog';button.type='button';button.className='station-train-button';button.textContent='Clear backlog';button.title='Skip queued analysis to live and delete unreviewed detections and their media. Human-reviewed evidence is preserved.';
 document.querySelector('.station-header').append(button);
 const style=document.createElement('style');style.textContent='.station-header #clearBacklog{margin-left:0;white-space:nowrap}.station-header:has(#clearBacklog) #trainNow{margin-left:auto}@media(max-width:600px){.station-header:has(#clearBacklog) .station-page-title{display:none}.station-header:has(#trainNow):has(#clearBacklog) .station-brand{display:none}}';document.head.append(style);
 let watching=false,submitting=false,lastCompleted=null,seenBacklog=false,expectedRequest=null,requestGeneration=0;
 function render(state){if(submitting||(watching&&expectedRequest&&state.request_id!==expectedRequest)||(watching&&!expectedRequest&&state.request_id===lastCompleted&&!state.busy))return;if(state.phase==='complete'&&state.request_id!==lastCompleted){lastCompleted=state.request_id;if(seenBacklog||watching)window.dispatchEvent(new CustomEvent('station-backlog-cleared'));}seenBacklog=true;button.disabled=submitting||!!state.busy;button.textContent=state.busy?'Clearing…':'Clear backlog';if(!watching)return;
  let message='Clearing backlog…';
  if(state.phase==='complete'){const review=state.review||{};message=`Cleared ${(review.frames_cleared||0).toLocaleString()} unreviewed detections and ${(review.videos_cleared||0).toLocaleString()} videos. Deleted ${(review.media_files_deleted||0).toLocaleString()} media files (${((review.media_bytes_deleted||0)/1024**3).toFixed(2)} GiB). Human-reviewed evidence kept.${review.media_deferred?' Some active items are awaiting media cleanup.':''}`;if(state.analysis?.skipped==='generation_transition')message+=' Capture changed during cleanup; analysis will follow the new capture.';watching=false;}
  if(state.phase==='error'){message='Backlog cleanup could not finish: '+state.error;watching=false;}
  window.stationNotifications.set('backlogNotice',message,state.phase==='error');
 }
 async function poll(){const generation=requestGeneration;try{const r=await fetch('/api/backlog',{cache:'no-store',signal:AbortSignal.timeout(8000)});if(r.ok){const state=await r.json();if(generation===requestGeneration&&!submitting)render(state);}}catch{}}
 button.onclick=async()=>{if(button.disabled)return;requestGeneration++;expectedRequest=null;submitting=true;watching=true;button.disabled=true;button.textContent='Clearing…';window.stationNotifications.set('backlogNotice','Clearing backlog…');try{const a=await fetch('/api/labeled-frames/token',{cache:'no-store'});if(!a.ok)throw Error('Station unavailable');const {token}=await a.json();const r=await fetch('/api/backlog/clear',{method:'POST',headers:{'X-Lab-Token':token,'Content-Type':'application/json'},body:'{}'});if(!r.ok)throw Error('Request failed');const state=await r.json();expectedRequest=state.request_id;submitting=false;render(state);window.dispatchEvent(new Event('review-filter-change'));}catch{ submitting=false;window.stationNotifications.set('backlogNotice','Checking whether the backlog cleanup started…');await poll();}};
 pollWhileVisible(poll,3000,true);
})();

// The operator camera switch and workspace buttons share the same capture state.
(()=>{
 if(window.FIELD_PUBLIC_READ_ONLY===true)return;
 const toggle=document.getElementById('autoCaptureToggle');
 const workspace=['/label-videos','/models','/metrics'].includes(location.pathname);
 if(!toggle&&!workspace)return;
 const control=toggle||document.createElement('button');
 const feedback=document.getElementById('autoCaptureFeedback');
 if(toggle){
  document.getElementById('autoCaptureControl').hidden=false;
 }else{
  const header=document.querySelector('.station-header');if(!header)return;
  control.id='pauseCapture';control.type='button';control.className='station-train-button';
  control.style.marginLeft='0';control.style.whiteSpace='nowrap';
  header.insertBefore(control,document.getElementById('clearBacklog'));
 }
 let paused=null,pending=false,available=false,saving=false,revision=0,confirmedAt=null,requestedPause=null;
 function render(value=paused,message=''){
  const transition=message||(pending?(value?'Pausing…':'Resuming…'):'');
  control.disabled=!available||saving||pending;
  control.setAttribute('aria-busy',String(saving||pending));
  if(toggle){
   toggle.checked=value===false;
   feedback.textContent=transition||(!available?'Waiting for capture status':'');
  }else{
   control.textContent=transition||(value?'Resume capture':'Pause capture');
   control.setAttribute('aria-pressed',String(value===true));
   control.title=available?'':'Waiting for capture status';
  }
 }
 function accept(value,waiting){
  if(typeof value!=='boolean')throw Error('Capture status unavailable');
  paused=value;pending=waiting===true;available=true;confirmedAt=Date.now();
  if(requestedPause===null)return;
  if(value!==requestedPause){
   window.stationNotifications.set('capturePauseNotice','Auto capture is still '+(value?'off':'on')+'. Try the switch again.',true);
  }else if(pending){
   window.stationNotifications.set('capturePauseNotice',value?'Pausing auto capture…':'Resuming auto capture…');
   return;
  }else{
   window.stationNotifications.set('capturePauseNotice',value?'Auto capture paused.':'Auto capture resumed.');
  }
  requestedPause=null;
 }
 async function poll(){
  if(saving)return;
  const current=++revision;
  try{
   const response=await fetch('/api/live/capture',{cache:'no-store',signal:AbortSignal.timeout(8000)});
   if(!response.ok)throw Error('Capture status unavailable');
   const state=await response.json();
   if(current!==revision)return;
   accept(state.capture_paused,state.pending);
  }catch{
   if(current!==revision)return;
   if(confirmedAt===null||Date.now()-confirmedAt>=15000)available=false;
  }
  render();
 }
 async function setPaused(requested){
  if(control.disabled||paused===null||requested===paused)return;
  if(confirmedAt===null||Date.now()-confirmedAt>=15000){available=false;render();await poll();if(!available||pending||requested===paused)return;}
  saving=true;revision++;requestedPause=requested;
  render(requested,requested?'Pausing…':'Resuming…');
  try{
   const auth=await fetch('/api/labeled-frames/token',{cache:'no-store',signal:AbortSignal.timeout(8000)});
   if(!auth.ok)throw Error('Station unavailable');
   const {token}=await auth.json();
   const response=await fetch('/api/live/pause',{method:'POST',headers:{'Content-Type':'application/json','X-Lab-Token':token},body:JSON.stringify({paused:requested}),signal:AbortSignal.timeout(65000)});
   const result=await response.json();
   if(!response.ok)throw Error(result.error||'Capture control failed');
   accept(result.paused,result.pending);
  }catch{
   available=false;confirmedAt=null;
   window.stationNotifications.set('capturePauseNotice','Checking whether auto capture changed…');
  }finally{
   saving=false;render();await poll();
  }
 }
 if(toggle)toggle.onchange=()=>setPaused(!toggle.checked);
 else control.onclick=()=>setPaused(!paused);
 render();
 pollWhileVisible(poll,5000,true);
})();

// A lightweight arrival hint; never fetch the object library just to show a dot.
(()=>{
 if(window.FIELD_PUBLIC_READ_ONLY===true||!['/','/models','/label-videos','/email-review'].includes(location.pathname))return;
 const button=document.getElementById('menuToggle');if(!button)return;
 const dot=document.createElement('span');dot.className='station-detection-dot';dot.hidden=true;dot.setAttribute('aria-hidden','true');button.append(dot);
 const reviewLink=document.querySelector('#mainNav a[href="/label-videos"]')||document.getElementById('labelTab');
 const reviewDot=document.createElement('span');reviewDot.className='station-review-dot';reviewDot.hidden=true;reviewDot.setAttribute('aria-hidden','true');reviewLink?.append(reviewDot);
 const key='field-station.detections-seen';let latest=null,seen=null,busy=false;
 let reviewing=['/label-videos','/email-review'].includes(location.pathname)||(location.pathname==='/'&&new URLSearchParams(location.search).get('view')==='label');
 try{seen=JSON.parse(localStorage.getItem(key));}catch{}
 function render(){const unread=!reviewing&&latest?.id&&seen&&latest.epoch>seen.epoch;dot.hidden=!unread;reviewDot.hidden=!unread;reviewLink?.setAttribute('aria-label',unread?'Review detections — new detections':'Review detections');button.setAttribute('aria-label',unread?'Open navigation — new detections':'Open navigation');}
 function acknowledge(){if(latest){seen=latest;try{localStorage.setItem(key,JSON.stringify(seen));}catch{}}render();}
 async function poll(){if(busy||document.hidden)return;busy=true;try{
  const r=await fetch('/api/detections/latest',{cache:'no-store',signal:AbortSignal.timeout(5000)});if(!r.ok)return;
  const value=await r.json();latest=typeof value.id==='string'&&Number.isFinite(value.epoch)?value:{id:null,epoch:0};
  if(!seen||reviewing)acknowledge();else render();
 }catch{}finally{busy=false;}}
 window.addEventListener('station-view',e=>{reviewing=e.detail==='label';if(reviewing)acknowledge();else render();void poll();});
 window.addEventListener('storage',e=>{if(e.key===key){try{seen=JSON.parse(e.newValue);}catch{}render();}});
 pollWhileVisible(poll,5000,true);
})();

// Small live preview on the review and model workspaces; one request at a time.
(()=>{
 if(!['/label-videos','/models'].includes(location.pathname))return;
 const pip=document.createElement('a');pip.id='stationLivePip';pip.href='/';pip.setAttribute('aria-label','Open Camera feed');
 const image=document.createElement('img');image.alt='Live camera preview';image.hidden=true;
 const status=document.createElement('span');status.className='pip-status';status.setAttribute('role','status');status.textContent='Connecting…';
 const badge=document.createElement('span');badge.className='pip-badge';badge.textContent='Connecting';badge.setAttribute('role','status');pip.append(image,status,badge);document.body.append(pip);
 let busy=false,timer=null,controller=null,currentUrl=null,stopped=false,frameAt=0,session=null,sessionAt=0,signal=null,signalAt=0,stateBusy=false,stateTimer=null;
 function renderBadge(){if(window.FIELD_PUBLIC_SNAPSHOT){badge.textContent='Snapshot';badge.dataset.state='snapshot';return;}let text='Connecting',state='connecting';if(signal?.camera_no_signal===true&&Date.now()-signalAt<7000){text='No signal';state='no-signal';}else if(frameAt&&Date.now()-frameAt<5000){if(session?.active?.state==='recording'&&Date.now()-sessionAt<7000&&!session.capture_paused&&!session.recording_paused){text='Recording';state='recording';}else{text='Live';state='live';}}badge.textContent=text;badge.dataset.state=state;}
 async function pollState(){if(stopped||stateBusy||document.hidden)return;stateBusy=true;try{await Promise.allSettled([['/api/live/session',v=>{session=v;sessionAt=Date.now();}],['/api/live/status',v=>{signal=v;signalAt=Date.now();}]].map(async([path,save])=>{save(await stationTelemetry.read(path));}));}finally{stateBusy=false;renderBadge();if(!stopped&&!document.hidden)stateTimer=setTimeout(pollState,3000);}}
 async function frame(){
  if(stopped||busy||document.hidden)return;busy=true;let failed=false,nextUrl=null;
  controller=new AbortController();const timeout=setTimeout(()=>controller?.abort(),8000);
  try{
   const response=await fetch('/api/live/frame?thumb=1',{cache:'no-store',priority:'low',signal:controller.signal});
   if(!response.ok)throw Error('Camera unavailable');
   nextUrl=URL.createObjectURL(await response.blob());const decoded=new Image();decoded.src=nextUrl;await decoded.decode();
   if(stopped||document.hidden)return;
   const previous=currentUrl;currentUrl=nextUrl;nextUrl=null;image.src=currentUrl;image.hidden=false;status.hidden=true;frameAt=Date.now();renderBadge();if(previous)URL.revokeObjectURL(previous);
  }catch{if(!stopped&&!document.hidden){failed=true;frameAt=0;renderBadge();image.hidden=true;status.textContent='Camera unavailable';status.hidden=false;}}
  finally{clearTimeout(timeout);if(nextUrl)URL.revokeObjectURL(nextUrl);busy=false;controller=null;if(!stopped&&!document.hidden)timer=setTimeout(frame,failed?5000:1500);}
 }
 document.addEventListener('visibilitychange',()=>{clearTimeout(timer);clearTimeout(stateTimer);if(document.hidden)controller?.abort();else{void frame();void pollState();}});
 window.addEventListener('pagehide',()=>{stopped=true;clearTimeout(timer);clearTimeout(stateTimer);controller?.abort();if(currentUrl)URL.revokeObjectURL(currentUrl);});
 window.addEventListener('pageshow',()=>{if(stopped){stopped=false;void frame();void pollState();}});
 void frame();void pollState();
})();

// Private station hardware status. Public pages neither render nor request it.
(()=>{
 if(window.FIELD_PUBLIC_READ_ONLY===true)return;
 const header=document.querySelector('.station-header');if(!header)return;
 const temperature=document.createElement('span');temperature.id='systemTemperature';temperature.textContent='CPU —';temperature.title='Field Mac CPU temperature';
 temperature.style.cssText='white-space:nowrap;font-size:11px;font-weight:400;font-variant-numeric:tabular-nums';header.insertBefore(temperature,document.getElementById('infoToggle'));
 function createWeatherReadout(viewer){
  const weather=document.createElement('span');
  weather.id='stationWeather';
  const setCameraView=live=>weather.toggleAttribute('data-off-camera',!live);
  setCameraView(!['label','test'].includes(new URLSearchParams(location.search).get('view')));
  window.addEventListener('station-view',event=>setCameraView(event.detail==='live'));
  weather.style.cssText='display:inline-flex;align-items:center;gap:4px;font-size:12px;line-height:1.3;font-variant-numeric:tabular-nums';
  const svgNS='http://www.w3.org/2000/svg';
  const icon=document.createElementNS(svgNS,'svg');
  for(const [key,value] of Object.entries({viewBox:'0 0 24 24',fill:'none',stroke:'currentColor','stroke-width':1.7,'stroke-linecap':'round','stroke-linejoin':'round',role:'img'}))icon.setAttribute(key,value);
  icon.style.cssText='display:block;flex:none;width:1.6em;height:1.6em';
  const path=document.createElementNS(svgNS,'path');
  icon.append(path);
  const readings=document.createElement('span');
  readings.className='camera-weather-readings';
  weather.append(icon,readings);
  viewer.append(weather);
  const cloud='M6 16a4 4 0 0 1-.3-8 6 6 0 0 1 11.5-.5A4.3 4.3 0 1 1 18 16Z';
  const sun='M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5';
  const unknown='M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM9.5 9a2.5 2.5 0 1 1 4 2c-1.2.9-1.5 1.3-1.5 2.5M12 17h.01';
  weather.dataset.unknownPath=unknown;
  return function renderWeather(sample){
   const available=Number.isFinite(sample?.observed_epoch);
   const condition=available && sample.conditions || 'Conditions unavailable';
   const symbols=[
    [/thunder/i,cloud+'M13 16l-3 4h4l-2 3'],
    [/snow|ice|freezing|sleet/i,cloud+'M8 19v3m-1.5-1.5h3M16 19v3m-1.5-1.5h3'],
    [/rain|drizzle|shower/i,cloud+'M8 19l-1 3m6-3-1 3m6-3-1 3'],
    [/fog|mist|haze|smoke/i,'M4 8h13M7 12h14M3 16h14M8 20h12'],
    [/partly|few clouds|mostly sunny/i,'M14 11a4 4 0 1 0-6-4M10 1v1M3 4l1 1M17 4l-1 1M19 9h2M5 20a4 4 0 1 1 1-7.9 5 5 0 0 1 9.5.4A3.8 3.8 0 1 1 17 20Z'],
    [/cloud|overcast/i,cloud],[/clear|fair|sun/i,sun]
   ];
   const drawing=symbols.find(([pattern])=>pattern.test(condition))?.[1]||unknown;
   if(path.getAttribute('d')!==drawing){
    path.setAttribute('d',drawing);
    const bounds=path.getBBox();
    icon.setAttribute('viewBox', [bounds.x+bounds.width/2-12,bounds.y+bounds.height/2-12,24,24].join(' '));
   }
   icon.setAttribute('aria-label',condition);
   const reading=(key,unit)=>Number.isFinite(sample[key])?Math.round(sample[key])+unit:'—';
   readings.textContent=available?[reading('temperature_2m','°F'),reading('relative_humidity_2m','% RH'),reading('pressure_hpa',' hPa')].join(' · '):'Weather unavailable';
   weather.title=available?[condition,sample.station,new Date(sample.observed_epoch*1000).toLocaleTimeString(),'National Weather Service'].filter(Boolean).join(' · '):condition;
  };
 }
 const viewer=document.getElementById('liveViewer');
 const renderWeather=viewer ? createWeatherReadout(viewer) : null;
 renderWeather?.(null);
 async function poll(){
  let delay=15000;
  if(!document.hidden){try{
   const response=await fetch('/api/system-temperature',{cache:'no-store',signal:AbortSignal.timeout(5000)});if(!response.ok)throw Error();const value=await response.json();
   temperature.textContent=value.available&&Number.isFinite(value.celsius)?'CPU '+Math.round(value.celsius*9/5+32)+'°F':'CPU —';temperature.title=value.available?'Field Mac CPU temperature':'Field Mac CPU temperature unavailable';
   renderWeather?.(value.weather);
   if(value.sampling&&!value.available)delay=2000;
  }catch{renderWeather?.(null);temperature.textContent='CPU —';temperature.title='Field Mac CPU temperature unavailable';}}
  setTimeout(poll,delay);
 }
 poll();
})();

// Private station settings persist on the external capture volume.
(()=>{
 if(window.FIELD_PUBLIC_READ_ONLY===true)return;
 const nav=document.getElementById('mainNav');if(!nav)return;
 const open=document.createElement('button');open.type='button';open.id='stationSettingsOpen';open.textContent='Settings';nav.append(open);
 const dialog=document.createElement('dialog');dialog.id='stationSettings';dialog.setAttribute('aria-labelledby','stationSettingsTitle');
 dialog.innerHTML='<form method="dialog" class="settings-heading"><h2 id="stationSettingsTitle">Settings</h2><button aria-label="Close settings" value="close">×</button></form><label class="settings-option" for="daytimeDetection"><span>Daytime detection</span><input id="daytimeDetection" type="checkbox" role="switch" disabled></label><label class="settings-option" for="nighttimeDetection"><span>Nighttime detection</span><input id="nighttimeDetection" type="checkbox" role="switch" disabled></label><label class="settings-option" for="retainAnomalousOnly"><span>Keep only anomalous automatic captures</span><input id="retainAnomalousOnly" type="checkbox" role="switch" aria-describedby="retainAnomalousHelp" disabled></label><p id="retainAnomalousHelp">While enabled, only detections the model marks anomalous can save a new automatic capture. Existing captures and manual recordings are kept.</p><label class="settings-option" for="negativeBacklogLimit"><span>Limit non-anomalous frames</span><input id="negativeBacklogLimit" type="checkbox" role="switch" aria-describedby="negativeBacklogHelp" disabled></label><label id="negativeBacklogCountRow" class="settings-option settings-delay" for="negativeBacklogCount" hidden><span>Frame limit</span><select id="negativeBacklogCount" disabled><option value="250">250</option><option value="500">500</option><option value="1000" selected>1,000</option><option value="2500">2,500</option><option value="5000">5,000</option></select></label><p id="negativeBacklogHelp">Automatically remove excess machine-only, non-anomalous detections, day or night. Human-reviewed frames, starred evidence, and manual recordings are kept. New and actively reviewed frames may temporarily exceed the limit.</p><label class="settings-option" for="daytimeAutoCleanup"><span>Daytime auto-cleanup</span><input id="daytimeAutoCleanup" type="checkbox" role="switch" disabled></label><label class="settings-option settings-delay" for="daytimeCleanupDelay"><span>Delete after</span><select id="daytimeCleanupDelay" disabled><option value="10800">3 hours</option><option value="21600">6 hours</option><option value="43200">12 hours</option><option value="86400">24 hours</option></select></label><p id="daytimeCleanupHelp">Delete machine-only, non-anomalous daytime detections after the selected time from capture. Runs during daylight; nighttime detections, human-reviewed training data, starred evidence, and manual recordings are kept.</p><label class="settings-option" for="reviewAutoTraining"><span>Auto-train from new reviews</span><input id="reviewAutoTraining" type="checkbox" role="switch" aria-describedby="reviewAutoTrainingHelp" disabled></label><label id="reviewTrainingCountRow" class="settings-option settings-delay" for="reviewTrainingCount" hidden><span>New reviews before training</span><select id="reviewTrainingCount" disabled><option value="100">100</option><option value="250">250</option><option value="500" selected>500</option><option value="1000">1,000</option><option value="2500">2,500</option><option value="5000">5,000</option><option value="10000">10,000</option><option value="25000">25,000</option><option value="50000">50,000</option><option value="100000">100,000</option></select></label><p id="reviewAutoTrainingHelp">Train all four models after this many newly saved human reviews. Runs one training sequence at a time; reviews saved during training count toward the next run.</p><p id="stationLocation">Automatic location: unknown</p><p id="stationSettingsStatus" role="status"></p>';
 const retainOnly=dialog.querySelector('#retainAnomalousOnly');
 document.body.append(dialog);const dayDetection=dialog.querySelector('#daytimeDetection'),nightDetection=dialog.querySelector('#nighttimeDetection');const autoTrain=dialog.querySelector('#reviewAutoTraining'),trainCount=dialog.querySelector('#reviewTrainingCount'),cap=dialog.querySelector('#negativeBacklogLimit'),capCount=dialog.querySelector('#negativeBacklogCount'),toggle=dialog.querySelector('#daytimeAutoCleanup'),delay=dialog.querySelector('#daytimeCleanupDelay'),status=dialog.querySelector('[role=status]');toggle.setAttribute('aria-describedby','daytimeCleanupHelp');delay.setAttribute('aria-describedby','daytimeCleanupHelp');let confirmed={negative_backlog_enabled:false,negative_backlog_limit:1000,daytime_auto_cleanup:false,after_seconds:10800},busy=false;
 const chromeLabel=document.createElement('label');
 chromeLabel.className='settings-option';
 chromeLabel.innerHTML='<span>Hide camera feed controls</span><input type="checkbox" role="switch" aria-describedby="cameraChromeHelp">';
 const chromeHelp=document.createElement('p');chromeHelp.id='cameraChromeHelp';
 chromeHelp.textContent='On this browser, tap the feed or press Escape to show the controls again.';
 dialog.querySelector('.settings-option').before(chromeLabel,chromeHelp);
 const chromeToggle=chromeLabel.querySelector('input'),chromeKey='field-station.hide-camera-chrome';
 function syncChrome(hidden){
  chromeToggle.checked=hidden;
  document.body.classList.toggle('hide-camera-chrome',hidden);
 }
 function readChrome(){try{return localStorage.getItem(chromeKey)==='1';}catch{return false;}}
 function setChrome(hidden){
  try{localStorage.setItem(chromeKey,hidden?'1':'0');}catch{}
  syncChrome(hidden);
 }
 syncChrome(readChrome());
 chromeToggle.onchange=()=>setChrome(chromeToggle.checked);
 window.addEventListener('storage',e=>{if(e.key===chromeKey||e.key===null)syncChrome(readChrome());});
 const fadeLabel=document.createElement('label');
 fadeLabel.className='settings-option';
 fadeLabel.innerHTML='<span>Dim camera overlays when idle</span><input id="fadeCameraOverlays" type="checkbox" role="switch">';
 chromeHelp.after(fadeLabel);
 const fadeToggle=fadeLabel.querySelector('input'),fadeKey='field-station.fade-camera-overlays';
 function applyFade(enabled){
  fadeToggle.checked=enabled;
  document.body.dataset.cameraFade=enabled?'on':'off';
  if(!enabled)document.body.classList.remove('chrome-idle');
  window.dispatchEvent(new Event('camera-fade-change'));
 }
 function readFade(){try{return localStorage.getItem(fadeKey)!=='off';}catch{return true;}}
 applyFade(readFade());
 fadeToggle.onchange=()=>{
  try{localStorage.setItem(fadeKey,fadeToggle.checked?'on':'off');}catch{}
  applyFade(fadeToggle.checked);
 };
 window.addEventListener('storage',e=>{if(e.key===fadeKey||e.key===null)applyFade(readFade());});
 const camera=document.getElementById('liveViewer');
 if(camera){
  const canRestore=()=>chromeToggle.checked&&document.body.classList.contains('live-mode')&&!document.body.classList.contains('compact-camera')&&!document.querySelector('dialog[open]');
  camera.addEventListener('click',e=>{if(canRestore()){e.preventDefault();e.stopImmediatePropagation();setChrome(false);}},{capture:true});
  window.addEventListener('keydown',e=>{if(e.key==='Escape'&&!e.repeat&&canRestore()){e.preventDefault();setChrome(false);}});
 }
 const zoneLabel=document.createElement('label');
 zoneLabel.className='settings-option';
 zoneLabel.innerHTML='<span>Detection zone</span><input type="checkbox" role="switch" disabled>';
 const zoneSwitch=zoneLabel.querySelector('input');
 const zoneEditor=document.createElement('div');
 zoneEditor.hidden=true;
 zoneEditor.innerHTML='<p>Drag a rectangle around the area to monitor. Detections use the center of each object.</p><canvas width="640" height="360" tabindex="0" aria-label="Detection zone. Drag to draw, use arrow keys to move, or Shift and arrows to resize."></canvas><button type="button">Save zone</button><span role="status" aria-live="polite"></span>';
 const zoneCanvas=zoneEditor.querySelector('canvas'),zoneSave=zoneEditor.querySelector('button'),zoneStatus=zoneEditor.querySelector('span');
 Object.assign(zoneCanvas.style,{display:'block',width:'100%',height:'auto',touchAction:'none',cursor:'crosshair',marginBottom:'.5rem'});
 const zoneAnchor=dialog.querySelector('.settings-option');
 const zoneGroup=document.createElement('div');
 zoneGroup.style.marginBlockEnd='16px';
 zoneGroup.append(zoneLabel,zoneEditor);
 zoneAnchor.before(zoneGroup);
 let zoneSaved=[0,0,1,1],zoneDraft=zoneSaved.slice(),zoneOn=false,zoneBusy=false,zoneStart=null,zonePhoto=null,zoneLoadId=0;
 function paintZone(){
  const ctx=zoneCanvas.getContext('2d'),w=zoneCanvas.width,h=zoneCanvas.height;
  ctx.fillStyle='#242424';ctx.fillRect(0,0,w,h);
  if(zonePhoto)ctx.drawImage(zonePhoto,0,0,w,h);
  const [l,t,r,b]=zoneDraft;
  ctx.beginPath();ctx.rect(0,0,w,h);ctx.rect(l*w,t*h,(r-l)*w,(b-t)*h);
  ctx.fillStyle='rgba(0,0,0,.55)';ctx.fill('evenodd');
  ctx.strokeStyle='#fff';ctx.lineWidth=Math.max(2,w/320);
  ctx.strokeRect(l*w,t*h,(r-l)*w,(b-t)*h);
  zoneSave.disabled=zoneBusy||!zoneOn||zoneSaved.every((v,i)=>v===zoneDraft[i]);
 }
 function loadZonePhoto(){
  const seq=++zoneLoadId,img=new Image();
  zonePhoto=null;paintZone();
  img.onload=()=>{if(seq!==zoneLoadId)return;zonePhoto=img;zoneCanvas.width=Math.min(960,img.naturalWidth);zoneCanvas.height=Math.round(zoneCanvas.width*img.naturalHeight/img.naturalWidth);paintZone();};
  img.onerror=()=>{if(seq===zoneLoadId)zoneStatus.textContent='Camera preview unavailable.';};
  img.src='/api/live/frame?t='+Date.now();
 }
 function renderZone(s){
  zoneOn=s.zone_enabled===true;zoneSaved=(s.zone_bounds||[0,0,1,1]).slice();zoneDraft=zoneSaved.slice();
  zoneSwitch.checked=zoneOn;zoneSwitch.disabled=zoneBusy;zoneEditor.hidden=!zoneOn;paintZone();
 }
 function point(e){const b=zoneCanvas.getBoundingClientRect();return [Math.min(1,Math.max(0,(e.clientX-b.left)/b.width)),Math.min(1,Math.max(0,(e.clientY-b.top)/b.height))];}
 zoneCanvas.onpointerdown=e=>{if(zoneBusy||!e.isPrimary||e.button!==0)return;zoneStart=point(e);zoneCanvas.setPointerCapture(e.pointerId);};
 zoneCanvas.onpointermove=e=>{if(!zoneStart||!e.isPrimary)return;const [x,y]=point(e),[a,b]=zoneStart;zoneDraft=[Math.min(x,a),Math.min(y,b),Math.max(x,a),Math.max(y,b)];paintZone();};
 zoneCanvas.onpointerup=e=>{if(!zoneStart||!e.isPrimary)return;zoneCanvas.onpointermove(e);zoneStart=null;if(zoneDraft[2]<=zoneDraft[0]||zoneDraft[3]<=zoneDraft[1])zoneDraft=zoneSaved.slice();paintZone();};
 zoneCanvas.onpointercancel=()=>{zoneStart=null;zoneDraft=zoneSaved.slice();paintZone();};
 zoneCanvas.onkeydown=e=>{
  const axis={ArrowLeft:[0,-1],ArrowRight:[0,1],ArrowUp:[1,-1],ArrowDown:[1,1]}[e.key];
  if(!axis||zoneBusy)return;e.preventDefault();
  const [i,sign]=axis,d=zoneDraft.slice(),step=sign*.01;
  if(e.shiftKey)d[i+2]=Math.min(1,Math.max(d[i]+.01,d[i+2]+step));
  else{const move=Math.max(-d[i],Math.min(1-d[i+2],step));d[i]+=move;d[i+2]+=move;}
  zoneDraft=d;paintZone();
 };
 async function commitZone(patch){
  if(zoneBusy)return;zoneBusy=true;zoneSwitch.disabled=true;zoneSave.disabled=true;zoneStatus.textContent='Saving…';
  try{
   const auth=await fetch('/api/labeled-frames/token',{cache:'no-store',signal:AbortSignal.timeout(10000)});
   if(!auth.ok)throw Error();const {token}=await auth.json();
   const response=await fetch('/api/settings',{method:'POST',headers:{'Content-Type':'application/json','X-Lab-Token':token},body:JSON.stringify(patch),signal:AbortSignal.timeout(10000)});
   if(!response.ok)throw Error();const state=await response.json();Object.assign(confirmed,{zone_enabled:state.zone_enabled,zone_bounds:state.zone_bounds});renderZone(state);zoneStatus.textContent='Saved';if(state.zone_enabled&&patch.zone_enabled)loadZonePhoto();
  }catch{zoneSwitch.checked=zoneOn;status.textContent='Detection zone could not be saved.';zoneStatus.textContent='Save failed. Try again.';}
  finally{zoneBusy=false;zoneSwitch.disabled=false;paintZone();}
 }
 zoneSwitch.onchange=()=>commitZone({zone_enabled:zoneSwitch.checked});
 zoneSave.onclick=()=>commitZone({zone_bounds:zoneDraft});
 function render(state){retainOnly.checked=state.retain_anomalous_only===true;retainOnly.disabled=busy;renderZone(state);dayDetection.checked=state.daytime_detection===true;nightDetection.checked=state.nighttime_detection===true;dayDetection.disabled=busy;nightDetection.disabled=busy;autoTrain.checked=state.auto_training_enabled===true;autoTrain.disabled=busy;trainCount.value=String(state.auto_training_reviews??500);trainCount.disabled=busy||!autoTrain.checked;dialog.querySelector('#reviewTrainingCountRow').hidden=!autoTrain.checked;const place=state.observation_location;dialog.querySelector('#stationLocation').textContent=place?.status==='known'?'Location: '+[place.county,place.state,place.country].join(', ')+' · automatic, county only':'Automatic location: unknown';confirmed=state;cap.checked=state.negative_backlog_enabled===true;cap.disabled=busy;capCount.value=String(state.negative_backlog_limit??1000);capCount.disabled=busy||!cap.checked;dialog.querySelector('#negativeBacklogCountRow').hidden=!cap.checked;toggle.checked=state.daytime_auto_cleanup===true;delay.value=String(state.after_seconds);toggle.disabled=busy;delay.disabled=busy||!toggle.checked;}
 async function load(){retainOnly.disabled=true;zoneSwitch.disabled=true;dayDetection.disabled=true;nightDetection.disabled=true;autoTrain.disabled=true;trainCount.disabled=true;cap.disabled=true;capCount.disabled=true;toggle.disabled=true;delay.disabled=true;status.textContent='Loading…';try{const r=await fetch('/api/settings',{cache:'no-store',signal:AbortSignal.timeout(10000)});if(!r.ok)throw Error();const state=await r.json();render(state);zoneStatus.textContent='';if(state.zone_enabled)loadZonePhoto();status.textContent='';}catch{status.textContent='Settings unavailable. Close and reopen to retry.';}}
 open.onclick=()=>{nav.hidden=true;document.getElementById('menuToggle').setAttribute('aria-expanded','false');dialog.showModal();void load();};
 dialog.addEventListener('close',()=>document.getElementById('menuToggle').focus());
 const saveSettings=async(event)=>{if(busy)return;const requested=event?.target===retainOnly?{retain_anomalous_only:retainOnly.checked}:{daytime_detection:dayDetection.checked,nighttime_detection:nightDetection.checked,auto_training_enabled:autoTrain.checked,auto_training_reviews:Number(trainCount.value),negative_backlog_enabled:cap.checked,negative_backlog_limit:Number(capCount.value),daytime_auto_cleanup:toggle.checked,after_seconds:Number(delay.value)};busy=true;retainOnly.disabled=true;autoTrain.disabled=true;trainCount.disabled=true;cap.disabled=true;capCount.disabled=true;toggle.disabled=true;delay.disabled=true;dayDetection.disabled=true;nightDetection.disabled=true;status.textContent='Saving…';try{const auth=await fetch('/api/labeled-frames/token',{cache:'no-store',signal:AbortSignal.timeout(10000)});if(!auth.ok)throw Error();const {token}=await auth.json();const response=await fetch('/api/settings',{method:'POST',headers:{'Content-Type':'application/json','X-Lab-Token':token},body:JSON.stringify(requested),signal:AbortSignal.timeout(10000)});if(!response.ok)throw Error();const state=await response.json();render(state);status.textContent='Saved';}catch{render(confirmed);status.textContent='Save could not be confirmed. Reopen settings to check.';}finally{busy=false;render(confirmed);}};
 autoTrain.onchange=()=>{dialog.querySelector('#reviewTrainingCountRow').hidden=!autoTrain.checked;void saveSettings();};trainCount.onchange=saveSettings;
 retainOnly.onchange=saveSettings;
 dayDetection.onchange=saveSettings;nightDetection.onchange=saveSettings;
 cap.onchange=()=>{dialog.querySelector('#negativeBacklogCountRow').hidden=!cap.checked;void saveSettings();};capCount.onchange=saveSettings;toggle.onchange=saveSettings;delay.onchange=saveSettings;
})();

// The station's coarse location, never the reviewing device's location.
(()=>{
 const viewer=document.getElementById('liveViewer');if(!viewer)return;
 const label=document.createElement('span');label.id='cameraLocation';label.className='camera-location';label.hidden=true;viewer.append(label);
 const rf=document.getElementById('rfOverlay');
 if(rf){const syncInk=()=>{const ink=rf.style.color||'#fff';if(label.style.color!==ink)label.style.color=ink;};new MutationObserver(syncInk).observe(rf,{attributes:true,attributeFilter:['style']});syncInk();}
 let timer,busy=false;
 async function refresh(){
  if(busy||document.hidden)return;busy=true;clearTimeout(timer);
  try{
   const response=await fetch('/api/location',{cache:'no-store',signal:AbortSignal.timeout(5000)});
   if(!response.ok)throw Error();const place=await response.json();
   const text=place.status==='known'&&typeof place.label==='string'?place.label:'';
   if(label.textContent!==text)label.textContent=text;label.hidden=!text;
  }catch{label.hidden=true;label.textContent='';}
  finally{busy=false;timer=setTimeout(refresh,30000);}
 }
 document.addEventListener('visibilitychange',()=>{if(!document.hidden)void refresh();});
 void refresh();
})();

// Aircraft radar and private center settings.
if(window.FIELD_PUBLIC_READ_ONLY!==true){const script=document.createElement("script");script.src="/air-traffic.js?v=camera-status-row-1";document.head.append(script);}

if(window.FIELD_PUBLIC_READ_ONLY!==true&&document.querySelector(".observation-metrics")){const script=document.createElement("script");script.src="/drive-storage.js?v=1";document.head.append(script);}

// Keep the original label in the accessibility tree and preserve the button's width.
(() => {
 const running = new WeakSet(), indications = new WeakMap();
 document.addEventListener('click', event => {
  const button = event.target.closest?.('button');
  if (!button || button.disabled || button.id === 'menuToggle') return;
  if (running.has(button)) {
   event.preventDefault();
   event.stopImmediatePropagation();
   return;
  }
  const handler = button.onclick;
  const earlier = indications.get(button);
  const indication = {previousBusy: earlier ? earlier.previousBusy : button.getAttribute('aria-busy')};
  indications.set(button,indication);
  if(getComputedStyle(button).position==='static')button.classList.add('station-action-relative');
  button.classList.add('station-action-pending');
  button.setAttribute('aria-busy','true');
  const minimum = new Promise(resolve => setTimeout(resolve,200));
  let work;
  if (handler) {
   const invoke = function(e) {
    button.onclick = handler;
    const result = handler.call(this,e);
    if (result && typeof result.then === 'function') {
     running.add(button);
     work = Promise.resolve(result);
    }
    return result;
   };
   button.onclick = invoke;
   setTimeout(() => { if (button.onclick === invoke) button.onclick = handler; },0);
  }
  // DOM event dispatch completes before a timer, including keyboard activation.
  setTimeout(async () => {
   try { await Promise.allSettled([minimum,work]); }
   finally {
    if(indications.get(button)!==indication)return;
    indications.delete(button);running.delete(button);
    const {previousBusy}=indication;
    button.classList.remove('station-action-pending','station-action-relative');
    if(previousBusy===null)button.removeAttribute('aria-busy');
    else button.setAttribute('aria-busy',previousBusy);
   }
  },0);
 },true);
})();
