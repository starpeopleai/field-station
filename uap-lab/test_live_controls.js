const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const html=fs.readFileSync(__dirname+'/static/index.html','utf8');
const source=fs.readFileSync(__dirname+'/static/app.js','utf8');
const ids=[...html.matchAll(/id="([^"]+)"/g)].map(m=>m[1]);
assert.equal(ids.length,new Set(ids).size);
const cameraControls=html.slice(html.indexOf('id="cameraControls"'),html.indexOf('id="rfOverlay"'));
assert.match(cameraControls,/aria-label="Camera controls">\s*<p id="liveStatus"[^>]*role="status"[^>]*><span class="status-dot"/);
assert(cameraControls.includes('id="liveStreamControl"')&&cameraControls.includes('id="sessionToggle"'));
assert(!html.includes('class="mark"'));
assert(!html.match(/id="sessionToggle"[^>]*\bchecked\b/));
const noop=()=>{};
function element(){return {hidden:false,value:'',checked:false,disabled:false,style:{},dataset:{},width:600,height:140,naturalWidth:1920,naturalHeight:1080,
 classList:{toggle:noop,add:noop,remove:noop},getContext:()=>({clearRect:noop,drawImage:noop,fillText:noop,fillRect:noop,strokeRect:noop,beginPath:noop,moveTo:noop,lineTo:noop,stroke:noop,setLineDash:noop,measureText:()=>({width:10})}),
 querySelector:()=>({textContent:""}),getBoundingClientRect:()=>({width:1280,height:800}),replaceChildren:noop,append:noop,setAttribute:noop,addEventListener:noop,focus:noop,pause:noop,closest:()=>null};}
const nodes=Object.fromEntries(ids.map(id=>[id,element()]));nodes.canvas.parentElement=element();nodes.labelSource.value='all';nodes.mainNav.hidden=true;nodes.infoPanel.hidden=true;
let active=null,failStart=false,failSession=false,clockMs=1000;const posts=[],gets=[];
const fixture={token:'test',free_bytes:100000,labels:['anomalous','bird'],videos:[],runs:[],model:null,publication:{enabled:true,phase:'published',url:'https://github.com/example/model'}};
const context={performance:{now:()=>clockMs},URLSearchParams,location:{search:"",href:"http://station/"},CustomEvent:class{},console,AbortController,Date,Math,Number,Map,Set,Uint8Array,Promise,
 document:{querySelector:()=>null,getElementById:id=>{assert(nodes[id],id);return nodes[id]},createElement:element,createTextNode:v=>v,createDocumentFragment:element,addEventListener:noop,body:element(),activeElement:null},
 window:{addEventListener:noop,dispatchEvent:noop},localStorage:{getItem:()=>null,setItem:noop,removeItem:noop},
 requestAnimationFrame:noop,ResizeObserver:class{observe(){}},setTimeout:()=>1,clearTimeout:noop,setInterval:noop,
 fetch:async(path,options={})=>{let data;if(!options.method)gets.push(path);
  if(options.method==='POST'){posts.push({path,body:JSON.parse(options.body)});if(path.endsWith('/start')){if(failStart)return {ok:false,json:async()=>({error:'Capture unavailable'})};active={id:'session-1',rf_records:2}}else if(path.endsWith('/stop'))active=null;data={};}
  else if(path==='/api/labeled-frames/token')data={token:'test'};
  else if(path==='/api/state')data=fixture;
  else if(path==='/api/live/session'){if(failSession)throw Error('Transient read failure');data={active,recent_manual:[]};}
  else if(path==='/api/live/status')data={objects:[],events:[]};
  else if(path==='/api/live/rf')data={receivers:{}};
  else throw Error('Unexpected request '+path);
  return {ok:true,json:async()=>data};}};
vm.createContext(context);vm.runInContext(source,context);
async function settle(){for(let i=0;i<30;i++)await Promise.resolve()}
(async()=>{await settle();assert(!gets.includes('/api/state'));assert.equal(vm.runInContext('token',context),'test');assert.equal(posts.length,0,'Page load must not start a session');assert.equal(nodes.sessionToggle.checked,false);
 assert.equal(nodes.sessionToggle.disabled,true);nodes.sessionToggle.checked=true;nodes.sessionToggle.onchange();await settle();assert.equal(posts.length,0,'Missing signal must not send a recording start');
 vm.runInContext("liveState={camera_no_signal:false};liveFrameReceivedAt=1000;updateLiveHealth()",context);
 nodes.sessionToggle.checked=true;nodes.sessionToggle.onchange();await settle();assert.equal(posts.at(-1).path,'/api/live/start');assert.equal(nodes.sessionToggle.checked,true);
 vm.runInContext("liveState.camera_no_signal=true;updateLiveHealth()",context);assert.equal(nodes.sessionToggle.disabled,false,'An existing recording must still be stoppable');assert.equal(nodes.sessionLabel.textContent,'Stop recording');
 nodes.sessionToggle.checked=false;nodes.sessionToggle.onchange();await settle();assert.equal(posts.at(-1).path,'/api/live/stop');assert.equal(posts.at(-1).body.session_id,'session-1');assert.equal(nodes.sessionToggle.checked,false);
 vm.runInContext("liveState.camera_no_signal=false;updateLiveHealth()",context);
 failStart=true;nodes.sessionToggle.checked=true;nodes.sessionToggle.onchange();await settle();assert.equal(nodes.sessionToggle.checked,false);
 nodes.menuToggle.onclick();assert.equal(nodes.mainNav.hidden,false);nodes.infoToggle.onclick();assert.equal(nodes.mainNav.hidden,true);assert.equal(nodes.infoPanel.hidden,false);
 assert.equal(nodes.rfStatus.textContent,'Waiting for receivers');
 assert.equal(nodes.sessionStatus.textContent,'');
 vm.runInContext("liveState={camera_no_signal:true};liveFrameReceivedAt=1000;updateLiveHealth()",context);
 assert.equal(nodes.noSignalCard.hidden,false);assert.equal(nodes.liveStatus.dataset.state,'no-signal');
 vm.runInContext("liveState={camera_no_signal:false};updateLiveHealth()",context);
 assert.equal(nodes.noSignalCard.hidden,true);assert.equal(nodes.liveStatus.dataset.state,'live');
 vm.runInContext("liveFrameReceivedAt=-5000;updateLiveHealth()",context);
 assert.equal(nodes.noSignalCard.hidden,true,'Brief reconnect retains the last image');
 assert.equal(nodes.liveStatus.dataset.state,'connecting','Retained image must not claim to be live');
 assert.equal(vm.runInContext('cameraReadyForRecording()',context),false,'Stale image cannot start recording');
 vm.runInContext("liveFrameReceivedAt=-20000;updateLiveHealth()",context);
 assert.equal(nodes.noSignalCard.hidden,false,'Sustained outage shows standby');
 vm.runInContext("liveFrameReceivedAt=null;updateLiveHealth()",context);assert.equal(nodes.noSignalCard.hidden,false);
 nodes.noSignalCard.hidden=true;
 const drawn=[];const canvasContext=nodes.liveBoxes.getContext();canvasContext.strokeRect=(...box)=>drawn.push(box);nodes.liveBoxes.getContext=()=>canvasContext;
 vm.runInContext("liveState={inference_epoch:Date.now()/1000,motion_epoch:Date.now()/1000,width:1920,height:1080,motion_objects:[{box:[1,2,3,4],label:'motion'}],objects:[{box:[10,20,30,40],label:'not_anomalous'},{box:[50,60,70,80],label:'anomalous'}]};paintLiveTags()",context);
 assert.equal(drawn.length,1,'Only anomalous matches should be drawn');assert.equal(drawn[0][0],50);
 const sampleCanvas=element();let brightness=255;
 sampleCanvas.getContext=()=>({drawImage:noop,getImageData:()=>({data:Array.from({length:32*16*4},(_,i)=>i%4===3?255:brightness)})});
 nodes.liveImage.getBoundingClientRect=()=>({left:0,top:0,right:1280,bottom:800,width:1280,height:800});
 nodes.rfOverlay.getBoundingClientRect=()=>({left:900,top:500,right:1240,bottom:780,width:340,height:280});
 context.sampleCanvas=sampleCanvas;
 for(const [level,color] of [[255,'#111111'],[140,'#111111'],[0,'#ffffff'],[140,'#ffffff'],[255,'#111111']]){
 brightness=level;vm.runInContext("rfSampleCanvas=sampleCanvas;rfSampleTime=0;paintRF('rfNarrow',null)",context);
 assert.equal(nodes.rfOverlay.style.color,color);assert.equal(nodes.rfOverlay.style.background,'transparent');
 }
 sampleCanvas.getContext=()=>{throw Error('Blocked pixel access')};
 vm.runInContext("rfSampleTime=0;paintRF('rfNarrow',null)",context);assert.equal(nodes.rfOverlay.style.color,'#111111','Keep the last measured contrast when a camera sample is unavailable');
 for(const [width,height] of [[1280,800],[390,844],[1920,1080],[2000,800]]){
 nodes.liveViewer.getBoundingClientRect=()=>({width,height});vm.runInContext('fitLiveStage()',context);
 const stageWidth=parseFloat(nodes.liveStage.style.width),stageHeight=parseFloat(nodes.liveStage.style.height);
 assert(stageWidth>=width&&stageHeight>=height,'Video must cover viewport');assert(Math.abs(stageWidth/stageHeight-16/9)<.00001,'Preserve aspect ratio');
 }
 vm.runInContext("liveState={camera_no_signal:false};liveFrameReceivedAt=performance.now();sessionState={recording_paused:'Recording paused—reclaiming storage'}",context);
 assert.equal(vm.runInContext('cameraReadyForRecording()',context),false,'Fresh preview does not permit recording during recovery');
 vm.runInContext('sessionState.recording_paused=null',context);
 assert.equal(vm.runInContext('cameraReadyForRecording()',context),true,'Recording available after recovery');
 // A missed sample must not discard confirmed state. A prolonged outage expires it.
 active={id:'stable',state:'recording'};await vm.runInContext('pollSession()',context);
 failSession=true;clockMs+=6000;
 vm.runInContext('liveFrameReceivedAt=performance.now()',context);
 await vm.runInContext('pollSession()',context);
 assert.equal(nodes.sessionToggle.disabled,false);
 assert.equal(nodes.sessionToggle.checked,true);
 assert.equal(nodes.liveStatus.dataset.state,'recording');
 assert(!nodes.sessionStatus.textContent.includes('unavailable'));
 const beforeDelay=posts.length;
 await vm.runInContext("manualSession('stop')",context);
 assert.equal(posts.length,beforeDelay,'A delayed read cannot stop an unconfirmed session');
 clockMs+=10000;vm.runInContext('liveFrameReceivedAt=performance.now();updateLiveHealth()',context);
 assert.equal(nodes.sessionToggle.disabled,true);
 assert.equal(nodes.sessionStatus.textContent,'Recording status unavailable');
 failSession=false;active={id:'replacement',state:'recording'};
 await vm.runInContext("manualSession('stop')",context);
 assert.equal(posts.length,beforeDelay,'Never stop a recording that replaced the one displayed');
 assert.equal(nodes.sessionToggle.disabled,false);
 assert(nodes.sessionStatus.textContent.includes('replacement'));
 const beforeSuggestionPosts=posts.length;
 vm.runInContext("current={id:'fixture',annotations:[]};state={labels:['bird','airplane']};drafts=[];frozen={native:true,time:.1,image:{}};activeSuggestion={id:'one',track_id:'bird-track',time:.1,bounds:{x:.1,y:.1,w:.1,h:.1}}",context);
 nodes.suggestionLabel.value='';nodes.useSuggestion.onclick();assert.equal(vm.runInContext('drafts.length',context),0,'Unknown label cannot be accepted');
 nodes.suggestionLabel.value='bird';nodes.useSuggestion.onclick();assert.equal(vm.runInContext('drafts.length',context),1);
 vm.runInContext("activeSuggestion={id:'two',track_id:'plane-track',time:.1,bounds:{x:.5,y:.5,w:.1,h:.1}}",context);nodes.suggestionLabel.value='airplane';nodes.useSuggestion.onclick();
 vm.runInContext("frozen.time=.2;activeSuggestion={id:'three',track_id:'bird-track',time:.2,bounds:{x:.2,y:.1,w:.1,h:.1}}",context);nodes.suggestionLabel.value='bird';nodes.useSuggestion.onclick();
 assert.equal(vm.runInContext('drafts.length',context),3);assert.equal(vm.runInContext('new Set(drafts.map(d=>d.track_id)).size',context),2);assert.equal(vm.runInContext('drafts[1].label',context),'airplane');assert.equal(posts.length,beforeSuggestionPosts,'Suggestions stay drafts until explicit review save');
 console.log('PASS: no auto-start; server-synchronized session switch; guarded Stop; failure rollback; panels; missing RF');
})().catch(e=>{console.error(e);process.exitCode=1});
