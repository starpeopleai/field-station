"""Persistent HTTP entry point while the lab is restarted for maintenance."""
import gzip
import re
import argparse,http.client,json,os,socket,time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from concurrent.futures import Future
from threading import Lock
from urllib.parse import urlsplit,parse_qs

HOP={'connection','keep-alive','proxy-authenticate','proxy-authorization','te','trailer','transfer-encoding','upgrade'}

def accepts_gzip(value):
 for option in value.lower().split(','):
  encoding,_,quality=option.strip().partition(';')
  if encoding.strip()=='gzip':
   if not quality:return True
   try:return 0 < float(quality.strip().removeprefix('q=')) <= 1
   except ValueError:return False
 return False

def maintenance(path):
 try:
  record=json.loads(path.read_text())
  if time.time()-record['started_epoch']>1800:return None
  os.kill(record['pid'],0)
  return record
 except (OSError,ValueError,KeyError,TypeError):return None

class StationHTTPServer(ThreadingHTTPServer):
    # HTTPS multiplexes a page of thumbnails into a burst of upstream connections.
    request_queue_size=128

class Frontend(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def send(self,data,status=200,mime='application/json'):
  self.send_response(status);self.send_header('Content-Type',mime);self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','no-store');self.end_headers()
  if self.command!='HEAD':self.wfile.write(data)
 def state(self):
  record=maintenance(self.server.marker)
  if record:return dict(available=False,phase='cleanup',title='Cleanup in progress',message='The station is clearing its backlog. Your saved labels and training data are retained. This page will return automatically.')
  connection=http.client.HTTPConnection('127.0.0.1',self.server.upstream,timeout=2)
  try:
   connection.request('GET','/api/service-health');response=connection.getresponse();value=json.loads(response.read())
   if response.status==200 and value.get('ready'):return dict(available=True,phase='ready',instance=value['instance'])
  except (OSError,http.client.HTTPException,ValueError,KeyError):pass
  finally:connection.close()
  return dict(available=False,phase='reconnecting',title='Reconnecting to Field Station',message='The web service is restarting or temporarily unavailable. This page will return automatically when it is ready.')
 def unavailable(self,state):
  if self.command in ('GET','HEAD') and not urlsplit(self.path).path.startswith('/api/') and ('.' not in urlsplit(self.path).path):
   self.send((self.server.static/'maintenance.html').read_bytes(),200,'text/html; charset=utf-8')
  else:self.send(json.dumps(dict(error=state.get('title','Request interrupted; please retry'),maintenance=not state.get('available',False))).encode(),503)
 def camera_frame(self):
  # YouTube visibility is applied by broadcast_camera, never to local preview.
  # Bypass the analysis process entirely; recording publishes atomic JPEGs here.
  try:
   with self.server.preview.open('rb') as source:
    stamp=os.fstat(source.fileno()).st_mtime
    if time.time()-stamp>3:raise OSError('Stale camera preview')
    unchanged=parse_qs(urlsplit(self.path).query).get('after')==[str(stamp)]
    raw=b'' if unchanged else source.read()
   self.send_response(204 if unchanged else 200);self.send_header('Content-Type','image/jpeg');self.send_header('Content-Length',str(len(raw)));self.send_header('X-Frame-Epoch',str(stamp));self.send_header('Cache-Control','no-store');self.end_headers()
   if self.command!='HEAD':self.wfile.write(raw)
  except OSError:self.send(b'{"error":"Camera preview unavailable"}',503)
 def camera_stream(self):
  # A single connection keeps dashboard polling from displacing the next frame.
  self.close_connection=True
  self.connection.settimeout(3)
  self.send_response(200)
  self.send_header('Content-Type','multipart/x-mixed-replace; boundary=frame')
  self.send_header('Cache-Control','no-store')
  self.send_header('Connection','close')
  self.end_headers()
  previous=None
  try:
   while True:
    stamp=self.server.preview.stat().st_mtime
    if time.time()-stamp>3:return
    if stamp!=previous:
     with self.server.preview.open('rb') as source:
      stamp=os.fstat(source.fileno()).st_mtime
      raw=source.read()
     header=f'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(raw)}\r\nX-Frame-Epoch: {stamp}\r\n\r\n'.encode()
     self.wfile.write(header+raw+b'\r\n')
     previous=stamp
    time.sleep(1/60)
  except OSError:return
 def existing_thumbnail(self,query):
  data=os.environ.get('UAP_LAB_DATA')
  key=query.get('id',[''])[0]
  if not data or query.get('thumb')!=['1'] or query.get('full')==['1'] or not re.fullmatch('[a-f0-9]{32}',key):return False
  folder=Path(data).parent/'notifications/outbox'/key
  try:
   if folder.is_symlink():return False
   event=json.loads((folder/'event.json').read_bytes())
   if not isinstance(event,dict):return False
   names=['color-native-object.png']
   native=event.get('native_crop') or 'native-object.png'
   if event.get('source_color_space')=='RGB' or not (folder/'color-detail.jpg').is_file():names.append(native)
   names.append('color-detail.jpg')
   for name in names:
    if not isinstance(name,str) or Path(name).name!=name:continue
    path=folder/name
    if path.is_symlink() or not path.is_file():continue
    data=path.read_bytes()
    mime='image/png' if data.startswith(b'\x89PNG\r\n\x1a\n') else 'image/jpeg' if data.startswith(b'\xff\xd8') else None
    if mime:
     self.send(data,200,mime);return True
  except (OSError,ValueError,TypeError):pass
  return False
 def library_state(self):
  # Share only overlapping identical reads. Mutations start a new generation.
  key=tuple((key,self.headers.get(key)) for key in ('Host','Authorization','Cookie','Accept-Encoding'))
  with self.server.library_lock:
   future=self.server.library_requests.get(key)
   owner=future is None
   if owner:
    future=Future();self.server.library_requests[key]=future
  if owner:
   upstream=http.client.HTTPConnection('127.0.0.1',self.server.upstream,timeout=120)
   try:
    headers={name:value for name,value in self.headers.items() if name.lower() not in HOP and name.lower()!='accept-encoding'}
    upstream.request('GET','/api/state',headers=headers)
    response=upstream.getresponse()
    future.set_result((response.read(),response.status,response.getheader('Content-Type','application/json')))
   except (OSError,http.client.HTTPException) as error:future.set_exception(error)
   finally:
    upstream.close()
    with self.server.library_lock:
     if self.server.library_requests.get(key) is future:del self.server.library_requests[key]
  try:self.send(*future.result())
  except (BrokenPipeError,ConnectionResetError):return
  except (OSError,http.client.HTTPException):self.unavailable(self.state())
 def forward(self):
  path=urlsplit(self.path).path
  if path=='/api/live/stream' and self.command=='GET' and self.server.preview is not None:self.camera_stream();return
  if path=='/api/live/frame' and self.command in ('GET','HEAD') and self.server.preview is not None:self.camera_frame();return
  if path=='/api/service-status':self.send(json.dumps(self.state()).encode());return
  if path in ('/maintenance.js', '/app-shell.css', '/ufo-engraving.png', '/fonts/IBMPlexMono-Regular.woff2', '/fonts/IBMPlexMono-SemiBold.woff2', '/fonts/IBMPlexMono-Bold.woff2'):
   file=self.server.static/path[1:];self.send(file.read_bytes(),200,{'.js':'text/javascript','.css':'text/css','.png':'image/png','.woff2':'font/woff2'}[file.suffix]);return
  if maintenance(self.server.marker):
   # Do not consume or retry a mutation during maintenance.
   self.close_connection=True;self.unavailable(self.state());return
  if path=='/api/label-queue/image' and self.command in ('GET','HEAD') and not self.headers.get('Range') and self.existing_thumbnail(parse_qs(urlsplit(self.path).query)):return
  if self.command=='GET' and self.path=='/api/state' and not self.headers.get('Range') and not self.headers.get('Authorization') and not self.headers.get('Cookie'):
   self.library_state();return
  if self.command=='POST' and path not in ('/api/objects/lease','/api/objects/label-receipts','/api/label-queue/status'):
   with self.server.library_lock:self.server.library_requests.clear()
  connection=http.client.HTTPConnection('127.0.0.1',self.server.upstream,timeout=120)
  started=False
  try:
   if self.headers.get('Transfer-Encoding'):self.send(b'{"error":"Content-Length required"}',411);return
   connection.putrequest(self.command,self.path,skip_host=True,skip_accept_encoding=True)
   for key,value in self.headers.items():
    if key.lower() not in HOP:connection.putheader(key,value)
   connection.putheader('Connection','close');connection.endheaders()
   remaining=int(self.headers.get('Content-Length',0))
   while remaining:
    chunk=self.rfile.read(min(1024*1024,remaining))
    if not chunk:raise ConnectionError('Interrupted upload')
    connection.send(chunk);remaining-=len(chunk)
   response=connection.getresponse()
   small_json=(self.command=='GET' and path in ('/api/live/status','/api/live/rf','/api/live/lband','/api/live/session') and response.status==200 and
               response.getheader('Content-Type','').startswith('application/json') and
               not self.headers.get('Range') and not response.getheader('Content-Encoding') and
               response.length is not None and 1024<=response.length<=2*1024*1024)
   packed=gzip.compress(response.read(),compresslevel=1,mtime=0) if small_json and accepts_gzip(self.headers.get('Accept-Encoding','')) else None
   self.send_response(response.status)
   for key,value in response.getheaders():
    if key.lower() in HOP or (packed is not None and key.lower() in ('content-length','etag','accept-ranges')):continue
    self.send_header(key,value)
   if small_json:self.send_header('Vary','Accept-Encoding')
   if packed is not None:
    self.send_header('Content-Encoding','gzip');self.send_header('Content-Length',str(len(packed)))
   self.send_header('Connection','close');self.end_headers();started=True;self.close_connection=True
   if packed is not None:self.wfile.write(packed);return
   if self.command!='HEAD':
    while True:
     chunk=response.read(256*1024)
     if not chunk:break
     self.wfile.write(chunk)
  except (OSError,http.client.HTTPException,ValueError):
   self.close_connection=True
   if not started:self.unavailable(self.state())
  finally:connection.close()
 def do_GET(self):self.forward()
 def do_HEAD(self):self.forward()
 def do_POST(self):self.forward()
 def log_message(self,*args):pass

def server(port,upstream,marker,static,bind='127.0.0.1'):
 result=StationHTTPServer((bind,port),Frontend);result.library_lock=Lock();result.library_requests={};result.daemon_threads=True;result.upstream=upstream;result.marker=Path(marker);result.static=Path(static);runtime=os.environ.get('XDG_RUNTIME_DIR');result.preview=Path(runtime)/'field-station/preview.jpg' if runtime else None;return result
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--port',type=int,default=8091);p.add_argument('--upstream',type=int,default=8092);p.add_argument('--marker',type=Path,default=Path(__file__).resolve().parent.parent/'run/web-maintenance.json');p.add_argument('--bind',default='127.0.0.1');a=p.parse_args()
 server(a.port,a.upstream,a.marker,Path(__file__).parent/'static',a.bind).serve_forever()
