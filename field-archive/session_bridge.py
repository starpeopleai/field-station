"""Authenticated handler extension: strict verified session files and byte ranges."""
from pathlib import Path
import json,re,os
NAMES={'video.mkv','video.mp4','video-annotated.mp4'}
def media(root,sid,name):
 if not re.fullmatch(r'[0-9TZ]+-[a-f0-9]{6}',sid) or name not in NAMES:raise ValueError('Invalid session media')
 folder=Path(root)/sid;p=folder/name
 if folder.is_symlink() or p.is_symlink():raise ValueError('Unsafe media')
 receipt=folder/'.session-offload-receipt.json'
 if receipt.is_file():
  r=json.loads(receipt.read_text());e=r['files'][name]
  if not r.get('verified'):raise ValueError('Not verified')
 else:
  r=json.loads((folder/'.replica-receipt.json').read_text())
  if not r.get('verified_at') or r.get('pending_files'):raise ValueError('Replica not verified')
  e=dict(bytes=r['destination_signatures'][name][0],destination_signature=r['destination_signatures'][name],sha256=r['hashes'][name])
 f=p.open('rb');s=os.fstat(f.fileno())
 if [s.st_size,s.st_mtime_ns]!=e['destination_signature']:
  f.close();raise ValueError('Archive changed since verification')
 return f,e

def serve(handler,root,sid,name):
 try:f,e=media(root,sid,name)
 except (OSError,KeyError,ValueError):handler.send_error(404);return
 with f:
  size=e['bytes'];start=0;end=size-1;value=handler.headers.get('Range')
  if value:
   m=re.fullmatch(r'bytes=(\d*)-(\d*)',value)
   if not m or not any(m.groups()):handler.send_error(416);return
   if m[1]:start=int(m[1]);end=min(end,int(m[2])) if m[2] else end
   else:start=max(0,size-int(m[2]))
   if start>end or start>=size:handler.send_error(416);return
  handler.send_response(206 if value else 200);handler.send_header('Content-Type','video/mp4' if name.endswith('.mp4') else 'video/x-matroska');handler.send_header('Accept-Ranges','bytes');handler.send_header('Content-Length',str(end-start+1));handler.send_header('X-Content-SHA256',e['sha256'])
  if value:handler.send_header('Content-Range',f'bytes {start}-{end}/{size}')
  handler.end_headers();f.seek(start);left=end-start+1
  try:
   while left:
    b=f.read(min(left,1024**2))
    if not b:break
    handler.wfile.write(b);left-=len(b)
  except (BrokenPipeError,ConnectionResetError):pass
