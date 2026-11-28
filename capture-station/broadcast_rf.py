"""Transparent broadcast spectrum overlay matching the camera page's plots."""
import io,json,math,os,threading,time
from pathlib import Path
from urllib.request import urlopen
from PIL import Image,ImageDraw,ImageFont

WIDTH=484
HEIGHT=283
LEFT=250
BOTTOM=26
OUTPUT_WIDTH=1280
OUTPUT_HEIGHT=720
FONT=Path(__file__).resolve().parents[1]/'uap-lab/static/fonts/IBMPlexMono-Regular.woff2'

def finite(value):
 return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value)

class SpectrumOverlay:
 def __init__(self):
  self.scales={};self.bright=False;self.font=ImageFont.truetype(str(FONT),40);self.small=ImageFont.truetype(str(FONT),32)
 def display_scale(self,role,values,now,fresh=True):
  values=[v for v in values if finite(v)]
  previous=self.scales.get(role)
  if not values:return previous[:2] if previous else (-100,-40)
  if previous and not fresh:return previous[:2]
  minimum,maximum=min(values),max(values);middle=(minimum+maximum)/2;span=max(20,maximum-minimum+6)
  low,high=middle-span/2,middle+span/2
  if previous:
   alpha=1-math.exp(-max(0,now-previous[2])/8)
   low=min(low,previous[0]+(low-previous[0])*alpha);high=max(high,previous[1]+(high-previous[1])*alpha)
  self.scales[role]=(low,high,now)
  return low,high
 def palette(self,frame):
  if frame is not None:
   w,h=frame.size
   box=(int(w*LEFT/1280),int(h*(OUTPUT_HEIGHT-BOTTOM-HEIGHT)/OUTPUT_HEIGHT),int(w*1250/1280),int(h*(OUTPUT_HEIGHT-BOTTOM)/OUTPUT_HEIGHT))
   pixels=list(frame.convert('RGB').crop(box).resize((32,16)).getdata())
   light=sum(.2126*r+.7152*g+.0722*b for r,g,b in pixels)/(255*len(pixels))
   if light>.65:self.bright=True
   elif light<.45:self.bright=False
  return (17,17,17,255) if self.bright else (255,255,255,255)
 def waterfall(self,ink,row,now):
  values=row.get('average_power_db') or []
  span=tuple(row['range_hz'])
  if getattr(self,'waterfall_span',None)!=span:
   self.waterfall_span=span;self.waterfall_rows={};self.waterfall_start=int(now)
  second=int(now);timestamp=row.get('timestamp')
  self.waterfall_rows={t:v for t,v in self.waterfall_rows.items() if second-60<t<=second}
  if finite(timestamp) and 0<=second-int(timestamp)<5:
   stamp=int(timestamp)
   if stamp not in self.waterfall_rows:
    measured=[v for v in values if finite(v)]
    if measured:
     opacity=[]
     for x in range(min(840,len(values))):
      width=min(840,len(values))
      v=max((v for v in values[x*len(values)//width:(x+1)*len(values)//width] if finite(v)),default=None)
      strength=max(0,min(1,(v+80)/40)) if finite(v) else 0
      opacity.append(round(255*strength))
     strip=Image.new('L',(len(opacity),1));strip.putdata(opacity)
     self.waterfall_rows[stamp]=strip.resize((828,1),Image.Resampling.NEAREST)
  plot=Image.new('L',(840,60))
  for t in range(max(self.waterfall_start,second-59),second+1):
   strip=self.waterfall_rows.get(t)
   if strip is None:plot.paste(210,(0,second-t,7,second-t+1))
   else:plot.paste(strip,(12,second-t))
  tinted=Image.new('RGBA',(840,777),ink);tinted.putalpha(plot.resize(tinted.size,Image.Resampling.NEAREST))
  return tinted
 def render(self,data,frame=None,now=None,standby=False):
  now=time.time() if now is None else now;ink=(155,201,140,255) if standby else self.palette(frame)
  data=data if isinstance(data,dict) else {};receivers=data.get('receivers',{}) or {}
  panel=Image.new('RGBA',(1768,1033))
  def text(x,y,value,font=None,right=False):draw.text((x,y),value,font=font or self.small,fill=ink,anchor='rt' if right else 'lt')
  fresh=[]
  for index,role in enumerate(('narrow','wide')):
   image=Image.new('RGBA',(840,1033));panel_offset=(index*928,0);draw=ImageDraw.Draw(image)
   row=receivers.get(role) or {};span=row.get('range_hz');values=row.get('maximum_db') or row.get('average_db');top=148
   valid=isinstance(span,(list,tuple)) and len(span)==2 and all(finite(x) for x in span) and span[1]>span[0] and isinstance(values,list) and bool(values)
   timestamp=row.get('timestamp');age=max(0,now-timestamp) if finite(timestamp) else None
   current=valid and age is not None and age<5;fresh.append(current)
   if not valid:
    text(0,top+55,('Narrow band' if index==0 else 'Wide band')+' · waiting for receiver');panel.alpha_composite(image,panel_offset);continue
   if role=='narrow':
    text(0,top+2,f'{span[0]/1e6:.0f}–{span[1]/1e6:.0f} MHz');text(840,top+2,'Now',right=True)
    image.paste(self.waterfall(ink,row,now),(0,top+42))
    for y in (42,430,819):draw.line((0,top+y,839,top+y),fill=(*ink[:3],89),width=2)
    text(840,top+845,'−60 s',right=True)
    text(0,top+845,('Average power' if row.get('average_power_db') else 'Awaiting power data') if current else 'Receiver stale')
    panel.alpha_composite(image,panel_offset)
    continue
   displayed=[]
   for x in range(840):
    start=int(x*len(values)/840);end=max(start+1,int((x+1)*len(values)/840));bins=[v for v in values[start:end] if finite(v)]
    if bins:displayed.append(max(bins))
   low,high=self.display_scale(role,displayed,now,current)
   text(0,top+2,f'{span[0]/1e6:.0f}–{span[1]/1e6:.0f} MHz');text(840,top+2,f'{high:.1f} dB',right=True)
   for y in (42,430,819):draw.line((0,top+y,839,top+y),fill=ink,width=2)
   points=[]
   for x in range(840):
    start=int(x*len(values)/840);end=max(start+1,int((x+1)*len(values)/840));bins=[v for v in values[start:end] if finite(v)]
    if not bins:
     if len(points)>1:draw.line(points,fill=ink,width=2)
     points=[];continue
    peak=max(bins);points.append((x,top+819-max(0,min(1,(peak-low)/(high-low)))*777))
   if len(points)>1:draw.line(points,fill=ink,width=2)
   text(840,top+845,f'{low:.1f} dB',right=True)
   if role=='wide' and span[0]<=1525e6<1660e6<=span[1]:
    left=(1525e6-span[0])/(span[1]-span[0])*840;right=(1660e6-span[0])/(span[1]-span[0])*840;center=(left+right)/2;label_x=max(0,min(center+20,580))
    draw.rectangle((left,top+42,right,top+819),fill=(*ink[:3],46 if self.bright else 77),outline=ink,width=1)
    draw.line([(center,top+42),(center,top+32),(label_x-4,top+22)],fill=ink,width=1);text(label_x,top+2,'1525–1660 MHz')
   if not current:text(0,top+845,('Last reading '+str(int(age))+'s ago' if age is not None else 'No timestamp')+' · reconnecting')
   panel.alpha_composite(image,panel_offset)
  draw=ImageDraw.Draw(panel)
  text(0,0,'RF spectrum',self.font)
  text(0,50,'Both receivers live' if all(fresh) else 'One receiver reconnecting' if any(fresh) else 'Waiting for receivers')
  return panel.resize((WIDTH,HEIGHT),Image.Resampling.LANCZOS)

def launch_icon(state,ink):
 # Match the weather symbols' 24-unit grid and 1.7-unit outline.
 image=Image.new('RGBA',(96,96))
 draw=ImageDraw.Draw(image)
 draw.ellipse((6,6,90,90),outline=ink,width=7)
 def stroke(points):
  draw.line([(round(4*x),round(4*y)) for x,y in points],fill=ink,width=7,joint='curve')
 # Upright silhouette with one open porthole and a detached exhaust flame.
 draw.polygon([(48,17),(55,26),(59,36),(59,46),(68,57),(68,65),
               (55,59),(54,62),(42,62),(41,59),(28,65),(28,57),
               (37,46),(37,36),(41,26)],fill=ink)
 draw.ellipse((43,32,53,42),fill=(0,0,0,0))
 draw.polygon([(42,67),(54,67),(48,79)],fill=ink)
 if state=='idle':
  stroke([(5,5),(19,19)])
 return image.resize((22,22),Image.Resampling.LANCZOS)

class OverlayPipe:
 def __init__(self,rf_path,preview_url=None,camera=None,tags_url='http://127.0.0.1:8091/api/live/status'):
  from broadcast_air_traffic import AircraftOverlay
  from broadcast_tags import TagOverlay
  from broadcast_watermark import Watermark
  self.tags_url=tags_url;self.tags={};self.tag_renderer=TagOverlay();self.watermark=Watermark()
  from launch_indicator import current
  self.launch_status=current
  self.launch_icons={(state,ink):launch_icon(state,ink)
                     for state in ('idle','active')
                     for ink in ((155,201,140,255),(17,17,17,255),(255,255,255,255))}
  self.aircraft=AircraftOverlay(Path(rf_path).parent.parent)
  self.camera=camera;self.rf_path=Path(rf_path);self.preview_url=preview_url;self.stop=threading.Event();self.renderer=SpectrumOverlay();self.frame=self.compose(self.renderer.render({}),True).tobytes();self.reader,self.writer=os.pipe()
 def compose(self,rf,standby=False,frame=None):
  canvas=Image.new('RGBA',(OUTPUT_WIDTH,OUTPUT_HEIGHT))
  self.watermark.draw(canvas,frame,standby,location_ink=(155,201,140,255) if standby else ((17,17,17,255) if self.renderer.bright else (255,255,255,255)))
  self.aircraft.draw(canvas,(155,201,140,255) if standby else ((17,17,17,255) if self.renderer.bright else (255,255,255,255)))
  self.tag_renderer.draw(canvas,self.tags,time.time(),standby)
  if standby:ImageDraw.Draw(canvas).rectangle((LEFT-10,OUTPUT_HEIGHT-BOTTOM-HEIGHT-10,LEFT+WIDTH+10,OUTPUT_HEIGHT-BOTTOM+10),fill=(8,19,13,242),outline=(155,201,140,255),width=1)
  canvas.alpha_composite(rf,(LEFT,OUTPUT_HEIGHT-BOTTOM-HEIGHT))
  ink=(155,201,140,255) if standby else ((17,17,17,255) if self.renderer.bright else (255,255,255,255))
  location=self.watermark.location
  launch=self.launch_status(self.aircraft.config)
  active=launch['state'] in ('scheduled','active','pending')
  place=(launch.get('place') or launch.get('country')) if active else ''
  caption=' in '.join(filter(None,(launch['text'],place)))
  font=location.font
  draw=ImageDraw.Draw(canvas)
  lines=['']
  for word in caption.split():
   candidate=(lines[-1]+' '+word).strip()
   if lines[-1] and draw.textlength(candidate,font=font)>480:lines.append(word)
   else:lines[-1]=candidate
  miles=launch.get('distance_miles') if active else None
  if miles is not None:lines.append(f"{miles:,} {'mile' if miles==1 else 'miles'} from your location")
  weather=location.weather_text or 'Weather unavailable'
  right=canvas.width-30
  text_x=right-math.ceil(max(draw.textlength(line,font=font) for line in [*lines,weather]))
  icon_x=text_x-31
  top=26;launch_height=max(22,15*len(lines))
  for i,line in enumerate(lines):
   draw.text((text_x,top+launch_height/2+(i-(len(lines)-1)/2)*15),line,font=font,anchor='lm',fill=ink)
  icon_y=top+(launch_height-22)//2
  if launch['state']=='unknown':draw.bitmap((icon_x,icon_y),location.icons[-1],fill=ink)
  else:canvas.alpha_composite(self.launch_icons[('active' if active else 'idle',ink)],(icon_x,icon_y))
  divider=top+launch_height+4
  draw.line((icon_x,divider,right,divider),fill=(*ink[:3],100),width=1)
  weather_y=divider+5
  mask=location.icons[location.icon_index] if location.weather_text else location.icons[-1]
  draw.bitmap((icon_x,weather_y),mask,fill=ink)
  draw.text((text_x,weather_y+11),weather,font=font,anchor='lm',fill=ink)
  return canvas
 def poll_tags(self):
  while not self.stop.is_set():
   try:
    with urlopen(self.tags_url,timeout=.4) as response:data=json.loads(response.read(1024*1024))
    self.tags=data if isinstance(data,dict) else {}
   except (OSError,ValueError):self.tags={}
   self.stop.wait(.25)
 def start(self):
  self.tags_thread=threading.Thread(target=self.poll_tags,daemon=True);self.tags_thread.start()
  self.render_thread=threading.Thread(target=self.refresh,daemon=True);self.write_thread=threading.Thread(target=self.write,daemon=True);self.render_thread.start();self.write_thread.start()
 def refresh(self):
  while not self.stop.is_set():
   try:data=json.loads(self.rf_path.read_text())
   except (OSError,ValueError):data={}
   frame=None;standby=False
   try:
    if self.camera:raw,standby=self.camera.current()
    else:
     with urlopen(self.preview_url,timeout=.5) as response:raw=response.read(8*1024*1024)
    frame=Image.open(io.BytesIO(raw));frame.load()
   except (OSError,ValueError):pass
   try:self.frame=self.compose(self.renderer.render(data,frame,standby=standby),standby,frame).tobytes()
   except (TypeError,ValueError,KeyError,AttributeError):self.frame=self.compose(self.renderer.render({}),True).tobytes()
   self.stop.wait(.2)
 def write(self):
  try:
   with os.fdopen(self.writer,'wb',buffering=0) as pipe:
    deadline=time.monotonic()
    while not self.stop.is_set():
     raw=memoryview(self.frame)
     while raw:
      written=pipe.write(raw)
      if not written:return
      raw=raw[written:]
     deadline+=.2;delay=deadline-time.monotonic()
     if delay<0:deadline=time.monotonic()
     else:self.stop.wait(delay)
  except (BrokenPipeError,OSError):pass
 def close(self):
  self.stop.set()
  try:os.close(self.reader)
  except OSError:pass
  if hasattr(self,'write_thread'):self.write_thread.join(timeout=2)
