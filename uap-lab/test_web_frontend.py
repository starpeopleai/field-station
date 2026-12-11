import gzip,http.client,json,os,tempfile,threading,time,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from web_frontend import server
class Backend(BaseHTTPRequestHandler):
 def do_GET(self):
  if self.path=='/api/disconnect':self.close_connection=True;return
  if self.path=='/api/service-health':data=b'{"ready":true,"instance":"one"}';status=200
  elif self.headers.get('Range'):data=b'abc';status=206
  elif self.path.startswith('/api/live/status'):data=json.dumps({'samples':[0]*5000}).encode();status=200
  else:data=b'working';status=200
  self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
 def do_POST(self):
  data=self.rfile.read(int(self.headers['Content-Length']));self.send_response(200);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
 def log_message(self,*args):pass
class FrontendTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.marker=Path(self.tmp.name)/'marker.json'
  self.backend=ThreadingHTTPServer(('127.0.0.1',0),Backend);threading.Thread(target=self.backend.serve_forever,daemon=True).start()
  self.front=server(0,self.backend.server_port,self.marker,Path(__file__).parent/'static');threading.Thread(target=self.front.serve_forever,daemon=True).start()
 def tearDown(self):
  self.front.shutdown();self.front.server_close();self.backend.shutdown();self.backend.server_close();self.tmp.cleanup()
 def request(self,path='/',method='GET',body=None,headers={}):
  c=http.client.HTTPConnection('127.0.0.1',self.front.server_port,timeout=5);c.request(method,path,body,headers);r=c.getresponse();out=(r.status,r.read());c.close();return out
 def test_camera_telemetry_negotiates_compression_without_altering_data(self):
  for encoding,expected in [('gzip','gzip'),('gzip;q=0',None),('identity',None)]:
   with self.subTest(encoding=encoding):
    c=http.client.HTTPConnection('127.0.0.1',self.front.server_port,timeout=3)
    try:
     c.request('GET','/api/live/status',headers={'Accept-Encoding':encoding})
     response=c.getresponse();raw=response.read()
     self.assertEqual(response.getheader('Content-Encoding'),expected)
     self.assertEqual(int(response.getheader('Content-Length')),len(raw))
     self.assertIn('Accept-Encoding',response.getheader('Vary'))
     self.assertEqual(json.loads(gzip.decompress(raw) if expected else raw),{'samples':[0]*5000})
    finally:c.close()
 def test_camera_frames_bypass_unavailable_lab_and_skip_duplicates(self):
  preview=Path(self.tmp.name)/'preview.jpg';preview.write_bytes(b'camera-jpeg');self.front.preview=preview
  self.backend.shutdown();self.backend.server_close()
  self.assertEqual(self.request('/api/live/frame'),(200,b'camera-jpeg'))
  self.assertEqual(self.request('/api/live/frame?after='+str(preview.stat().st_mtime)),(204,b''))
  os.utime(preview,(time.time()-10,time.time()-10))
  self.assertEqual(self.request('/api/live/frame')[0],503)
 def test_thumbnail_uses_existing_event_crop_and_falls_back_safely(self):
  root=Path(self.tmp.name);key='a'*32;folder=root/'notifications'/'outbox'/key
  folder.mkdir(parents=True);(folder/'event.json').write_text('{}')
  crop=folder/'native-object.png';png=b'\x89PNG\r\n\x1a\nexisting';crop.write_bytes(png)
  path='/api/label-queue/image?id='+key+'&thumb=1'
  with patch.dict(os.environ,{'UAP_LAB_DATA':str(root/'uap-lab')}):
   self.assertEqual(self.request(path),(200,png))
   self.assertEqual(self.request(path+'&full=1'),(200,b'working'))
   crop.unlink();crop.symlink_to(root/'outside.png');(root/'outside.png').write_bytes(png)
   self.assertEqual(self.request(path),(200,b'working'))
 def test_stream_delivers_new_jpegs_on_one_connection(self):
  preview=Path(self.tmp.name)/'preview.jpg';preview.write_bytes(b'first');self.front.preview=preview
  c=http.client.HTTPConnection('127.0.0.1',self.front.server_port,timeout=3)
  try:
   c.request('GET','/api/live/stream');response=c.getresponse()
   self.assertEqual(response.status,200)
   def read_frame():
    self.assertEqual(response.readline(),b'--frame\r\n')
    headers=http.client.parse_headers(response)
    frame=response.read(int(headers['Content-Length']))
    self.assertEqual(response.read(2),b'\r\n')
    return frame
   self.assertEqual(read_frame(),b'first')
   tmp=preview.with_suffix('.tmp');tmp.write_bytes(b'second');tmp.replace(preview)
   self.assertEqual(read_frame(),b'second')
  finally:c.close()
 def test_youtube_off_does_not_replace_local_camera_or_pip_frames(self):
  preview=Path(self.tmp.name)/'preview.jpg';preview.write_bytes(b'local-camera-frame');self.front.preview=preview
  youtube_off=SimpleNamespace(live_streaming=lambda:False,standby_frame=lambda:b'youtube-standby')
  with patch.dict('sys.modules',{'station_settings':youtube_off}):
   self.assertEqual(self.request('/api/live/frame'),(200,b'local-camera-frame'))
   self.assertEqual(self.request('/api/live/frame?after='+str(preview.stat().st_mtime)),(204,b''))
   self.assertEqual(self.request('/api/live/frame',method='HEAD'),(200,b''))
 def test_failed_request_with_healthy_backend_returns_retryable_error(self):
  status,body=self.request('/api/disconnect')
  self.assertEqual(status,503)
  value=json.loads(body);self.assertFalse(value['maintenance']);self.assertIn('retry',value['error'])
 def test_range_upload_and_health_forwarding(self):
  self.assertEqual(self.request('/video',headers={'Range':'bytes=0-2'}),(206,b'abc'))
  self.assertEqual(self.request('/api/save','POST',b'labels'),(200,b'labels'))
  self.assertTrue(json.loads(self.request('/api/service-status')[1])['available'])
 def test_cleanup_blocks_mutations_but_serves_screen_and_recovers(self):
  self.marker.write_text(json.dumps(dict(pid=os.getpid(),started_epoch=time.time())))
  self.assertIn(b'Field Station',self.request('/email-review?id=abc')[1])
  self.assertEqual(self.request('/api/save','POST',b'labels')[0],503)
  self.assertEqual(json.loads(self.request('/api/service-status')[1])['phase'],'cleanup')
  self.assertEqual(self.request('/maintenance.js')[0],200)
  self.assertIn(b'station-test-card',self.request('/tracks')[1])
  self.assertNotIn(b'station-spinner',self.request('/tracks')[1])
  self.assertIn(b'.station-test-card',self.request('/app-shell.css')[1])
  code,image=self.request('/ufo-engraving.png?v=original-restored-10');self.assertEqual(code,200);self.assertTrue(image.startswith(b'\x89PNG'))
  self.marker.unlink();self.assertEqual(self.request(),(200,b'working'))
 def test_unplanned_restart_and_stale_marker(self):
  self.marker.write_text(json.dumps(dict(pid=os.getpid(),started_epoch=time.time()-2000)))
  self.assertTrue(json.loads(self.request('/api/service-status')[1])['available'])
  self.backend.shutdown();self.backend.server_close()
  self.assertIn(b'Checking station status',self.request('/tracks')[1])
  self.assertEqual(json.loads(self.request('/api/service-status')[1])['phase'],'reconnecting')
  self.assertEqual(self.request('/ufo-engraving.png')[0],200)
if __name__=='__main__':unittest.main()
