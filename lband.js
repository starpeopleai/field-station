(() => {
  'use strict';
  const group = document.getElementById('rfOverlay');
  if (!group || window.FIELD_PUBLIC_READ_ONLY === true) return;
  const period = 50, retention = 3600, nativeBins = 5427;
  const lowDb = -74, highDb = -50;
  const panel = document.createElement('section');
  panel.id = 'lbandPanel';
  panel.setAttribute('aria-label', 'L-band waterfall');
  panel.innerHTML = `<div class="lband-heading"><h3>L-band waterfall</h3><button type="button" aria-haspopup="dialog">Expand</button></div>
    <canvas role="img" aria-label="Measured L-band power by frequency and time. Newest at top."></canvas>
    <div class="lband-ticks"><span>1525 MHz</span><span>1592.5</span><span>1660 MHz</span></div>
    <div class="lband-meta"><span class="lband-health">Connecting…</span>
    <span>−74 <i aria-hidden="true" class="lband-legend"></i> −50 dB</span></div>
    <div class="lband-detail" hidden><div class="lband-window"></div>
    <div>24.88 kHz native bins · 50 ms rows · relative receiver power</div>
    <div>Opacity shows the strongest bin in each column after averaging power across sweeps. Hatching marks missing measurements.</div>
    <output aria-live="off"></output></div>`;
  const dialog = document.createElement('dialog');
  dialog.id = 'lbandDialog';
  dialog.setAttribute('aria-label', 'Expanded L-band waterfall');
  document.body.append(dialog);
  group.classList.add('with-lband');
  group.append(panel);
  const canvas = panel.querySelector('canvas');
  const ctx = canvas.getContext('2d', {alpha: true});
  const button = panel.querySelector('button'), detail = panel.querySelector('.lband-detail');
  const health = panel.querySelector('.lband-health'), output = panel.querySelector('output');
  const windowLabel = panel.querySelector('.lband-window');
  let rows = new Map(), cursor = -1, newest = null, clock = null, lastScan = null;
  let generation = 0, request = null, timer = 0, raf = 0, gap = null;
  let columns = 0, receiver = '', clockRtt = Infinity, layoutAt = 0;
  let historyBefore = null, historyRequest = null;
  const renderDelay = 350;
  function stationTime() { return clock === null ? null : clock + performance.now(); }
  function anchor(server, start, stop) {
    const rtt = stop - start;
    const offset = server - (start + stop) / 2;
    if (clock === null || Math.abs(offset - clock) > 3000 && rtt < 1000) {
      clock = offset; clockRtt = rtt; newest = null;
    } else if (rtt <= clockRtt + 8) {
      clock += Math.max(-2, Math.min(2, offset - clock));
      clockRtt = rtt;
    }
  }
  // Read the actual ink assigned to the wide plot; both graphs change palette together.
  const swatch = document.createElement('canvas').getContext('2d', {willReadFrequently:true});
  let color = '', rgb = [255,255,255];
  function syncInk() {
    const next = group.style.color || getComputedStyle(group).color;
    if (next === color) return;
    color = next;
    swatch.fillStyle = color;
    swatch.fillRect(0,0,1,1);
    rgb = swatch.getImageData(0,0,1,1).data;
    dialog.style.color = color;
    // Repaint from measured rows so a palette change applies to the whole time window.
    newest = null;
  }
  function scale() {
    const dpr = window.devicePixelRatio || 1;
    canvas.style.maxWidth = Math.floor(nativeBins/dpr)+'px';
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const width = Math.min(nativeBins, Math.max(1, Math.round(rect.width*dpr)));
    const height = Math.max(1, Math.round(rect.height*dpr));
    if (width === columns && height === canvas.height) return;
    columns = width; canvas.width = width; canvas.height = height;
    gap = ctx.createImageData(width,1);

    rows.clear(); cursor = -1; newest = null; lastScan = null; generation++;
    delete canvas.dataset.newestSlot; health.textContent='Loading measured history…';
    historyBefore = null;
    if (historyRequest) historyRequest.abort();
    if (request) request.abort();
    schedule(0);
    windowLabel.textContent = (height*period/1000).toFixed(1)+' s of history · newest at top';
  }
  function gapAt(y,slot) {
    const data = gap.data;
    for (let x=0; x<columns; x++) {
      const i = x*4;
      data[i] = rgb[0]; data[i+1] = rgb[1]; data[i+2] = rgb[2];
      data[i+3] = (x+slot)%12 < 2 ? 80 : 0;
    }
    ctx.putImageData(gap,0,y);
  }
  function paint(slot) {
    const y = newest-slot;
    if (y<0 || y>=canvas.height) return;
    const row = rows.get(slot);
    if (!row) { gapAt(y,slot); return; }
    if (row.color !== color) {
      const data = row.image.data;
      for (let i=0; i<data.length; i+=4) {
        data[i] = rgb[0]; data[i+1] = rgb[1]; data[i+2] = rgb[2];
      }
      row.color = color;
    }
    ctx.putImageData(row.image,0,y);
  }
  function tick() {
    if (document.hidden || !panel.getClientRects().length) return;
    if (performance.now() >= layoutAt) { scale(); layoutAt = performance.now()+400; }
    syncInk();
    const time = stationTime();
    if (time === null || !columns) return;
    if (cursor < 0) { health.textContent='Waiting for scans'; return; }
    const target = Math.floor((time-renderDelay)/period)-1;
    // During normal delivery, draw only time slots the receiver has already passed.
    // If acquisition stops, the clock continues and unmeasured slots become visible.
    const next = time-lastScan < 1500 ? Math.min(target, cursor) : target;
    if (newest !== null && next <= newest) return;
    const height = canvas.height, jump = newest === null ? height : Math.min(height,next-newest);
    newest = next; canvas.dataset.newestSlot = String(newest);
    if (jump<height) {
      ctx.imageSmoothingEnabled = false;
      ctx.globalCompositeOperation = 'copy';
      ctx.drawImage(canvas,0,0,columns,height-jump,0,jump,columns,height-jump);
      ctx.globalCompositeOperation = 'source-over';
    }
    for (let i=jump-1; i>=0; i--) paint(newest-i);
    for (const key of rows.keys()) if (key<=newest-height) rows.delete(key);
    const age = lastScan === null ? Infinity : Math.max(0,(time-lastScan)/1000);
    let received = 0;
    for (let id = newest - 19; id <= newest; id++) if (rows.has(id)) received++;
    health.textContent = age<1.5 ? 'Live · '+received+'/20 rows' : Number.isFinite(age) ? 'Last scan '+Math.floor(age)+' s ago' : 'Waiting for scans';
  }
  function animate() {
    tick();
    raf = requestAnimationFrame(animate);
  }
  function unpack(strip) {
    const [slot,count,first,last,encoded] = strip;
    const raw = atob(encoded);
    if (!Number.isSafeInteger(slot) || !(count>0) || raw.length!==2*columns ||
        Math.floor(first/(period*1000))!==slot || Math.floor(last/(period*1000))!==slot || first>last) throw Error('Invalid measurement');
    const values = new Int16Array(columns), image = ctx.createImageData(columns,1);
    for (let i=0; i<columns; i++) {
      const signed = (raw.charCodeAt(2*i) | raw.charCodeAt(2*i+1)<<8)<<16>>16;
      values[i] = signed;
      const shade = Math.round(255*Math.max(0,Math.min(1,(signed/100-lowDb)/(highDb-lowDb))));
      const j = i*4;
      image.data[j+3] = shade;
    }
    return {slot,count,last,values,image};
  }
  function validateFeed(data) {
    if (data.columns!==columns || data.period_ms!==period || data.bins!==nativeBins ||
        data.low_hz!==1525000000 || data.high_hz!==1660000000 || !Number.isFinite(data.server_ms)) throw Error('Unexpected measurement format');
  }
  // Fetch older measurements separately so a large display can keep drawing the live edge.
  async function fillHistory(version) {
    if (historyRequest || historyBefore === null) return;
    const controller = new AbortController();
    historyRequest = controller;
    try {
      while (version === generation && !document.hidden && historyBefore !== null) {
        const span = Math.min(retention, canvas.height+20);
        const first = Math.floor(stationTime()/period)-span+1;
        if (historyBefore <= first) { historyBefore=null; break; }
        const count = Math.max(32, Math.min(256, Math.floor(200000/columns)));
        const upper = historyBefore;
        const lower = Math.max(first, upper-count);
        const query = new URLSearchParams({columns, after:lower-1, before:upper, limit:span});
        const timeout = setTimeout(()=>controller.abort(),8000);
        let data;
        try {
          const resp = await fetch('/api/live/lband?'+query,{cache:'no-store',signal:controller.signal});
          if (!resp.ok) throw Error('History unavailable');
          data = await resp.json();
        } finally { clearTimeout(timeout); }
        if (version !== generation || historyBefore !== upper) return;
        validateFeed(data);
        for (const strip of data.rows) {
          const row = unpack(strip);
          rows.set(row.slot,row);
          if (newest!==null) paint(row.slot);
        }
        historyBefore = lower;
      }
    } catch { /* The live poll retries the unfilled interval. */ }
    finally { historyRequest = null; }
  }
  function schedule(delay) { clearTimeout(timer); timer = setTimeout(poll,delay); }
  async function poll() {
    if (request || document.hidden || !columns || !panel.getClientRects().length) {schedule(300);return;}
    const version = generation, controller = new AbortController(), start = performance.now();
    request = controller;
    const timeout = setTimeout(()=>controller.abort(),10000);
    let wait = 140;
    try {
      const time = stationTime();
      const starting = cursor < 0 || (time !== null && Math.floor(time/period)-cursor > 128);
      const limit = Math.min(starting ? 64 : retention, canvas.height+20);
      const query = new URLSearchParams({columns, after:cursor, limit});
      const response = await fetch('/api/live/lband?'+query,{cache:'no-store',signal:controller.signal});
      if (!response.ok) throw Error('Receiver unavailable');
      const data = await response.json();
      if (version !== generation) return;
      validateFeed(data);
      anchor(data.server_ms,start,performance.now());
      if (receiver !== data.serial) { receiver=data.serial; panel.title='HackRF '+receiver.slice(-8); }
      for (const strip of data.rows) {
        const row = unpack(strip);
        rows.set(row.slot,row); cursor = Math.max(cursor,row.slot);
        lastScan = Math.max(lastScan||0,row.last/1000);
        if (newest!==null) paint(row.slot);
      }
      if (starting && data.rows.length) historyBefore = data.rows[0][0];
      tick();
      void fillHistory(version);
    } catch (e) {
      if (version===generation) {
        if (clock===null) health.textContent='Receiver unavailable · retrying';
        wait=500;
      }
    } finally {
      clearTimeout(timeout); request = null; schedule(version===generation?wait:0);
    }
  }
  canvas.addEventListener('pointermove',event=>{
    if (!dialog.open || newest===null) return;
    const rect = canvas.getBoundingClientRect();
    const x = Math.min(columns-1,Math.max(0,Math.floor((event.clientX-rect.left)*columns/rect.width)));
    const y = Math.min(canvas.height-1,Math.max(0,Math.floor((event.clientY-rect.top)*canvas.height/rect.height)));
    const slot = newest-y, row=rows.get(slot);
    const edge = col => (1525+135*Math.floor(col*nativeBins/columns)/nativeBins).toFixed(3);
    const utc = new Date(slot*period).toISOString().slice(11,23)+' UTC';
    output.textContent = utc+' · '+edge(x)+'–'+edge(x+1)+' MHz · '+(row?(row.values[x]/100).toFixed(2)+' dB · '+row.count+' sweeps':'No measurement');
  });
  function moved(expanded) {
    button.textContent=expanded?'Close':'Expand';detail.hidden=!expanded;
    if (expanded) output.textContent='Inspect a cell for its time, frequency range and power.';
    scale();tick();button.focus({preventScroll:true});
  }
  button.addEventListener('click',()=>{
    if(dialog.open) dialog.close();
    else {dialog.append(panel);dialog.showModal();moved(true);}
  });
  dialog.addEventListener('close',()=>{group.append(panel);moved(false);});
  const resize = new ResizeObserver(() => { layoutAt = 0; });
  resize.observe(canvas);
  document.addEventListener('visibilitychange',()=>{
    if(!document.hidden) {tick();schedule(0);}
  });
  window.addEventListener('pagehide',()=>{cancelAnimationFrame(raf);clearTimeout(timer);if(request)request.abort();});
  window.addEventListener('pageshow',()=>{cancelAnimationFrame(raf);animate();schedule(0);});
  scale();animate();
})();
