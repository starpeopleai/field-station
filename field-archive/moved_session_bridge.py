"""Read the user's canonical Archive/sessions tree without relocating its media."""
from pathlib import Path,PurePosixPath
import os,re,json,hashlib,mimetypes

def opened(root,sid,name):
 if not re.fullmatch(r'[0-9TZ]+-[a-f0-9]{6}',sid):raise ValueError('Invalid session')
 rel=PurePosixPath(name)
 if rel.is_absolute() or not rel.parts or any(p in ('..','.') or p.startswith('.') for p in rel.parts):raise ValueError('Unsafe file')
 folder=Path(root)/sid;p=folder.joinpath(*rel.parts)
 if not p.resolve().is_relative_to(folder.resolve()) or Path(root).is_symlink() or any(x.is_symlink() for x in [p,*p.parents] if x==folder or x.is_relative_to(folder)):raise ValueError('Unsafe link')
 f=p.open('rb');s=os.fstat(f.fileno());etag=hashlib.sha256(f'{sid}/{name}:{s.st_size}:{s.st_mtime_ns}'.encode()).hexdigest()
 e=dict(bytes=s.st_size,etag=etag,name=name)
 try:
  m=json.loads((folder/'manifest.json').read_text());known=m.get('files',{}).get(name,{})
  if known.get('bytes')==s.st_size and re.fullmatch('[a-f0-9]{64}',str(known.get('sha256',''))):e['sha256']=known['sha256']
 except (OSError,ValueError,AttributeError):pass
 return f,e

def serve(h,root,sid,name):
 try:f,e=opened(root,sid,name)
 except (OSError,ValueError):h.send_error(404);return
 with f:
  if h.headers.get('X-Archive-Info')=='1':
   body=json.dumps(e).encode();h.send_response(200);h.send_header('Content-Type','application/json');h.send_header('Content-Length',str(len(body)));h.end_headers();h.wfile.write(body);return
  if h.headers.get('If-Match') not in (None,e['etag']):h.send_error(412);return
  size=e['bytes'];start=0;end=size-1;value=h.headers.get('Range')
  if value:
   m=re.fullmatch(r'bytes=(\d*)-(\d*)',value)
   if not m or not any(m.groups()):h.send_error(416);return
   if m[1]:start=int(m[1]);end=min(end,int(m[2])) if m[2] else end
   else:start=max(0,size-int(m[2]))
   if start>end or start>=size:h.send_error(416);return
  h.send_response(206 if value else 200);h.send_header('Content-Type',mimetypes.guess_type(name)[0] or 'application/octet-stream');h.send_header('Content-Length',str(max(0,end-start+1)));h.send_header('ETag',e['etag']);h.send_header('Accept-Ranges','bytes')
  if e.get('sha256'):h.send_header('X-Content-SHA256',e['sha256'])
  if value:h.send_header('Content-Range',f'bytes {start}-{end}/{size}')
  h.end_headers();f.seek(start);remaining=end-start+1
  try:
   while remaining>0:
    b=f.read(min(1024**2,remaining))
    if not b:break
    h.wfile.write(b);remaining-=len(b)
  except (BrokenPipeError,ConnectionResetError):pass
