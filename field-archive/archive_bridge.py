"""Authenticated read-only recovery of verified archives over the private mesh."""
import argparse,hashlib,hmac,json,os,plistlib,re,subprocess,tarfile
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path,PurePosixPath
import sys
sys.path.insert(0,str(Path(__file__).parent))
from urllib.parse import unquote,urlsplit
from archive_pool import available, signature

def package(root,key,direct=False):
 if not re.fullmatch('[a-f0-9]{64}',key):raise ValueError('Invalid archive identity')
 folder=Path(root)/key
 if folder.is_symlink():raise ValueError('Unsafe archive')
 unit=json.loads((folder/'manifest.json').read_text());receipt=json.loads((folder/'receipt.json').read_text())
 identity=hashlib.sha256(json.dumps(unit,sort_keys=True,separators=(',',':')).encode()).hexdigest()
 if identity!=key or not receipt.get('verified') or receipt.get('fingerprint')!=key:raise ValueError('Archive not verified')
 if direct:
  archive=folder/'recording.tar'
  if archive.is_symlink() or signature(archive)!=receipt.get('archive_signature'):raise ValueError('Unverified archive bytes')
 else:
  copy=json.loads((folder/'.replica-receipt.json').read_text())
  if not copy.get('verified_at') or copy.get('pending_files'):raise ValueError('Incomplete replica')
 return folder,unit

def member(root,key,name,direct=False):
 p=PurePosixPath(name)
 if p.is_absolute() or '..' in p.parts:raise ValueError('Unsafe member')
 folder,unit=package(root,key,direct)
 entry=next((e for e in unit['files'] if e['path']==name),None)
 if not entry:raise FileNotFoundError(name)
 archive=folder/'recording.tar'
 if archive.is_symlink():raise ValueError('Unsafe archive')
 bundle=tarfile.open(archive,'r:');item=bundle.getmember(name)
 try:
  if item.islnk():
   if not any(e['path']==item.linkname and e['sha256']==entry['sha256'] for e in unit['files']):raise ValueError('Unverified archive link')
   item=bundle.getmember(item.linkname)
  if not item.isfile() or item.size!=entry['bytes']:raise ValueError('Invalid archived member')
  return bundle,bundle.extractfile(item),entry
 except BaseException:
  bundle.close()
  raise

def handler(cfg):
 primary=dict(volume=cfg['volume'],root=cfg['root'],uuid=cfg['uuid'])
 stores=[primary,*cfg.get('additional_roots',[])]
 def locate(key):
  if not re.fullmatch('[a-f0-9]{64}',key):raise ValueError('Invalid archive identity')
  online=False
  for store in stores:
   if not available(store):continue
   online=True
   root=Path(store['root']);direct=store.get('direct',False)
   try:package(root,key,direct)
   except (OSError,ValueError,KeyError):continue
   return root,direct
  if not online:raise ConnectionError('Archive volumes offline')
  raise FileNotFoundError('Verified archive unavailable')
 class Handler(BaseHTTPRequestHandler):
  def do_GET(self):
   if not hmac.compare_digest(self.headers.get('Authorization',''),'Bearer '+cfg['token']):self.send_error(403);return
   path=unquote(urlsplit(self.path).path);parts=path.split('/',3)
   if len(parts)==4 and parts[1] in ('v2','v3'):
    if not available(primary):self.send_error(503);return
    if parts[1]=='v3':
     from moved_session_bridge import serve
     base=Path(primary['volume'])/'sessions'
    else:
     from session_bridge import serve
     base=Path(primary['root']).parent/'sessions'
    return serve(self,base,parts[2],parts[3])
   if len(parts)!=4 or parts[1]!='v1':self.send_error(404);return
   key,name=parts[2:]
   bundle=None;inp=None
   try:
    root,direct=locate(key)
    if name=='manifest.json':
     _,unit=package(root,key,direct);body=json.dumps(unit).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body);return
    bundle,inp,entry=member(root,key,name,direct)
    size=entry['bytes'];start=0;end=size-1
    value=self.headers.get('Range')
    if value:
     match=re.fullmatch(r'bytes=(\d+)-(\d+)',value)
     if not match:self.send_error(416);return
     start,end=map(int,match.groups())
     if not 0<=start<=end<size:self.send_error(416);return
     inp.seek(start)
    remaining=end-start+1
    self.send_response(206 if value else 200)
    if value:self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
    self.send_header('Content-Type','application/octet-stream');self.send_header('Content-Length',str(remaining));self.send_header('X-Content-SHA256',entry['sha256']);self.end_headers()
    while remaining:
     block=inp.read(min(remaining,1024**2))
     if not block:break
     self.wfile.write(block);remaining-=len(block)
   except (BrokenPipeError,ConnectionResetError):pass
   except ConnectionError:self.send_error(503)
   except (ValueError,OSError,KeyError,tarfile.TarError):
    if bundle is None:self.send_error(404)
   finally:
    if inp:inp.close()
    if bundle:bundle.close()
  def log_message(self,*args):pass
 return Handler

def main(cfg):
 ThreadingHTTPServer((cfg['host'],cfg['port']),handler(cfg)).serve_forever()
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--config',required=True);a=p.parse_args();main(json.loads(Path(a.config).read_text()))
