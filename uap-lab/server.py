#!/usr/bin/env python3
import html, json, mimetypes, os, re, secrets, shutil, threading, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit,parse_qs,unquote
import lab
import dashboard_reports

TOKEN=secrets.token_urlsafe(32)
INSTANCE=uuid.uuid4().hex
LIVE=None
PUBLISHER=None
class StationHTTPServer(ThreadingHTTPServer):
    # HTTPS multiplexes a page of thumbnails into a burst of upstream connections.
    request_queue_size=128

class Handler(BaseHTTPRequestHandler):
    def json(self,value,status=200):
        self.json_bytes(json.dumps(value).encode(),status)
    def json_bytes(self,data,status=200):
        self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(data)
    def file(self,path,mime=None,download_name=None):
        if not path.is_file():self.send_error(404);return
        size=path.stat().st_size;start,end=0,size-1;partial=False
        value=self.headers.get('Range')
        if value:
            m=re.fullmatch(r'bytes=(\d*)-(\d*)',value)
            if not m or not any(m.groups()):self.send_error(416);return
            if m[1]:start=int(m[1]);end=min(end,int(m[2])) if m[2] else end
            else:start=max(0,size-int(m[2]))
            if start>end or start>=size:
                self.send_response(416);self.send_header('Content-Range',f'bytes */{size}');self.send_header('Content-Length','0');self.end_headers();return
            partial=True
        self.send_response(206 if partial else 200);self.send_header('Content-Type',mime or mimetypes.guess_type(path.name)[0] or 'application/octet-stream');self.send_header('Accept-Ranges','bytes');self.send_header('Content-Length',str(end-start+1));self.send_header('X-Content-Type-Options','nosniff')
        if download_name:
            self.send_header('Content-Disposition',f'attachment; filename="{download_name}"')
        if partial:self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
        self.end_headers()
        with path.open('rb') as f:
            f.seek(start);remaining=end-start+1
            while remaining:
                data=f.read(min(1024*1024,remaining))
                if not data:break
                self.wfile.write(data);remaining-=len(data)
    def do_GET(self):
        try:
            url=urlsplit(self.path);q=parse_qs(url.query);p=url.path
            if p in ('/training','/test-model'):
                self.send_response(302);self.send_header('Location','/models');self.send_header('Content-Length','0');self.end_headers();return
            if p=='/api/hq/snapshot':
                from hq_sync import snapshot
                value=snapshot(lab.DATA)
                if 'gzip' in self.headers.get('Accept-Encoding',''):
                    import gzip
                    raw=gzip.compress(json.dumps(value).encode(),compresslevel=1);self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Encoding','gzip');self.send_header('Content-Length',str(len(raw)));self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(raw)
                else:self.json(value)
                return
            if p=='/api/location':
                from station_location import location_at,display_label
                place=location_at(lab.DATA.parent);self.json(dict(place,label=display_label(place)));return
            if p=='/api/settings':
                from station_settings import settings
                self.json(settings(lab.DATA.parent));return
            if p in dashboard_reports.ROUTES:
                self.json_bytes(dashboard_reports.render(p));return
            if p in ('/api/email-review/formation','/api/email-review/formation/tracks','/api/email-review/formation/video'):
                import formation_overlay as overlay
                key=q['id'][0]
                result=overlay.status(lab.DATA,key)
                if p.endswith('/video') and q.get('download')==['1']:
                    base=overlay.folder(lab.DATA,key)
                    revision=q.get('revision',[result.get('revision','')])[0]
                    if not re.fullmatch('[a-f0-9]{32}',revision):
                        self.send_error(404);return
                    job=base/revision
                    variant=q.get('variant',['measured'])[0]
                    names={'measured':'formation-overlay','predicted':'formation-predicted'}
                    if variant not in names or overlay.read(job/'status.json').get('state')!='ready':
                        self.send_error(404);return
                    name=names[variant]
                    self.file(job/(name+'.mp4'),'video/mp4',download_name=f'{key}-{name}.mp4');return
                if p.endswith(('/tracks','/video')):
                    if result.get('state')!='ready':raise ValueError('Overlay is still preparing')
                    job=overlay.folder(lab.DATA,key)/result['revision']
                    if p.endswith('/tracks'):
                        tracks=overlay.read(job/'tracks.json')
                        if q.get('predict')==['1']:
                            from formation_prediction import predict
                            tracks['predictions']=predict(tracks['tracks'])
                        self.json(tracks)
                    else:self.file(job/'formation-overlay.mp4','video/mp4')
                else:self.json(result)
                return
            if p=='/api/email-review/tags':
                from video_tags import status
                self.json(status(lab.DATA,q.get('id',[''])[0]));return
            if p=='/api/rf/experiment':
                from rf_experiment import status
                from rf_transmit import controller
                self.json(dict(status(),**controller(lab.DATA.parent).status(),token=TOKEN));return
            if p=='/api/ce5':
                from ce5_audio import player
                self.json(player(lab.DATA.parent).status());return
            if p=='/api/model-inspector':
                import model_settings,detection_settings
                value=model_settings.state(lab.DATA);value.update(token=TOKEN,detection_settings=detection_settings.state(lab.DATA));self.json(value);return
            if p=='/api/detection-settings':
                import detection_settings
                self.json(detection_settings.state(lab.DATA));return
            if p=='/api/detection-preview':
                import detection_preview
                self.json(detection_preview.status(q.get('key',[''])[0]));return
            if p=='/api/training-control':
                from auto_training.manual_training import Control
                self.json(Control().status());return
            if p=='/api/detections/latest':
                from recognition.recognition_alerts import notice_path
                self.json(lab.read(notice_path(lab.DATA.parent/'notifications/outbox'),{}));return
            if p=='/manual-review':
                from manual_recordings import register_review
                key=register_review(lab.DATA,lab.STATION,q.get('session',[''])[0])
                self.send_response(303);self.send_header('Location','/email-review?id='+key);self.send_header('Content-Length','0');self.end_headers();return
            if p=='/api/objects':
                if 'score_id' in q:
                    from object_model_scores import requested_results
                    self.json(requested_results(lab.DATA,q['score_id']));return
                from detection_library import shared_page
                from object_model_scores import decorate
                value=shared_page(lab.DATA,q.get('view',['all'])[0],q.get('before',[''])[0],q.get('limit',['100'])[0],classification=q.get('classification',[None])[0],review_status=q.get('review_status',[None])[0],captured_from=q.get('captured_from',[None])[0],captured_to=q.get('captured_to',[None])[0])
                from label_queue import lease_videos
                lease_videos(lab.DATA,[r['id'] for r in value.get('items',[]) if r.get('kind')=='detection'])
                if q.get('captured_from') or q.get('captured_to'):
                    from capture_time_filter import bounds,matching_clips
                    from sustained_motion import clips_in_range
                    limits=bounds(q.get('captured_from',[None])[0],q.get('captured_to',[None])[0])
                    value['capture_clips']=clips_in_range(lab.DATA,lab.STATION,*limits)+matching_clips(lab.DATA,*limits)
                self.json(decorate(lab.DATA,value));return
            if p in ('/tracks','/labels'):
                self.send_response(302);self.send_header('Location','/label-videos');self.send_header('Content-Length','0');self.end_headers();return
            if p=='/api/label-queue':
                from label_queue import listing
                self.json(listing(lab.DATA,q.get('before',[''])[0],q.get('limit',['100'])[0],q.get('source',['detections'])[0]));return
            if p=='/events':
                self.send_response(302);self.send_header('Location','/label-videos');self.send_header('Content-Length','0');self.end_headers();return
            if p=='/api/label-queue/video-image':
                from label_queue import video_image
                self.file(video_image(q['id'][0]));return
            if p=='/api/label-queue/image':
                from label_queue import image_path
                self.file(image_path(lab.DATA,q['id'][0],q.get('full',['0'])[0]=='1'));return
            if p=='/api/backlog':
                from backlog_control import status
                self.json(status());return
            if p=='/api/drive-storage':
                if self.headers.get('X-Lab-Token')!=TOKEN:self.json(dict(error='Private station access required'),403);return
                from drive_storage import status
                self.json(status(lab.DATA.parent));return
            if p=='/api/system-temperature':
                from system_temperature import status
                from station_weather import live as weather
                from air_traffic import settings as radar_settings
                import time as weather_clock
                root=lab.DATA.parent
                self.json(dict(status(),weather=weather(root,radar_settings(root),weather_clock.time())));return
            if p in ('/api/air-traffic','/api/air-traffic/settings','/api/air-traffic/detection'):
                if self.headers.get('X-Lab-Token')!=TOKEN:self.json(dict(error='Private station access required'),403);return
                import air_traffic
                if p.endswith('/settings'):result=air_traffic.settings(lab.DATA.parent)
                elif p.endswith('/detection'):
                    from email_review import folder_for
                    folder=folder_for(lab.DATA,q['id'][0]);event=lab.read(folder/'event.json',{})
                    result=air_traffic.detection(lab.DATA.parent,folder,event)
                else:
                    from launch_indicator import current as launch_status
                    result=air_traffic.live(lab.DATA.parent)
                    result['launch_indicator']=launch_status(result.get('center'))
                self.json(result);return
            if p=='/api/service-health':self.json(dict(ready=True,instance=INSTANCE));return
            if p=='/training':
                data=(lab.DATA/'provisional-training/report.html').read_text()+'<link rel="stylesheet" href="/app-shell.css?v=3"><script src="/app-shell.js?v=5" defer></script>'
                data=data.encode();self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data);return
            if p=='/api/training-history':self.json(lab.read(lab.DATA/'provisional-training/history.json',{}));return
            if p=='/api/email-review':
                from sustained_motion import playback_url
                from email_review import detail,prepare
                key=q['id'][0]
                if q.get('playback')==['1'] and not q.get('asset'):
                    info=detail(lab.DATA,key,playback_only=True)
                    if info['clip']['state']=='preparing':
                        def prepare_playback():
                            try:prepare(lab.DATA,key)
                            except Exception:pass  # prepare records the failure for the next poll.
                        threading.Thread(target=prepare_playback,daemon=True).start()
                    self.json(info);return
                info=detail(lab.DATA,key)
                info['continuous_video_url']=playback_url(lab.DATA,lab.STATION,info['event'])
                from starred_trim import context_editor
                info['continuous_trim_url']=context_editor(lab.DATA,key)
                asset=q.get('asset',[''])[0]
                if asset:
                    from starred_trim import binding
                    from review_playback import indexed_times
                    source=binding(lab.DATA,key,asset)
                    if source is None:raise ValueError('Recording unavailable')
                    times=indexed_times(source)
                    if not times:raise ValueError('Recording has no video frames')
                    info['clip']=dict(state='ready',frame_times=times,event_time=times[0])
                    info['annotations']=[]
                from detection_actions import stars
                prefix='review:'+key+':'
                info['starred_samples']=[k[len(prefix):] for k in stars(lab.DATA) if k.startswith(prefix)]
                if info['clip']['state']=='preparing':
                    def build():
                        try:prepare(lab.DATA,key)
                        except Exception:pass
                    threading.Thread(target=build,daemon=True).start()
                self.json(dict(info,token=TOKEN));return
            if p=='/trim-recording':
                self.send_response(302);self.send_header('Location','/review-detection?'+url.query);self.end_headers();return
            if p=='/api/email-review/trim/source':
                from starred_trim import binding
                source=binding(lab.DATA,q['id'][0],q['asset'][0])
                if source is None:raise ValueError('Recording unavailable')
                self.file(source,'video/mp4');return
            if p=='/api/email-review/trim/video':
                from video_trim import download
                from starred_trim import binding,output
                key=q['id'][0]
                asset=q.get('asset',['review.mp4'])[0]
                target=output(lab.DATA,key,asset) if binding(lab.DATA,key,asset) else download(lab.DATA,key)
                if isinstance(target,str):
                    self.send_response(302);self.send_header('Location',target);self.end_headers();return
                self.file(target,'video/mp4');return
            if p=='/api/email-review/trim':
                from video_trim import status
                from starred_trim import binding,status as starred_status
                key=q['id'][0];asset=q.get('asset',['review.mp4'])[0]
                self.json(starred_status(lab.DATA,key,asset) if binding(lab.DATA,key,asset) else status(lab.DATA,key));return
            if p=='/api/email-review/video':
                from email_review import folder_for
                from review_playback import playback_path
                key=q['id'][0];folder_for(lab.DATA,key)
                self.file(playback_path(lab.DATA,key),'video/mp4');return
            if p=='/api/labeled-image':
                from labeled_frames import gallery_image
                self.file(gallery_image(q['source'][0],q['id'][0],q['annotation'][0]));return
            if p=='/api/labeled-frames/token':self.json(dict(token=TOKEN,pending_reset=lab.read(lab.DATA/'review-pending-reset.json',{})));return
            if p=='/api/labeled-frames':
                from labeled_frames import listing
                self.json(listing(q.get('label',[''])[0],q.get('search',[''])[0],q.get('offset',['0'])[0],q.get('limit',['100'])[0],q.get('video',[''])[0]));return
            if p=='/api/tracks':
                folder=lab.video_path(q['id'][0]);meta=lab.read(folder/'video.json')
                if not meta:raise ValueError('Video not found')
                self.json(dict(id=meta['id'],name=meta['name'],annotations=lab.read(folder/'annotations.json',[])));return
            if p=='/api/annotation':
                folder=lab.video_path(q['id'][0]);aid=lab.checked_id(q['annotation'][0]);annotation=next((a for a in lab.read(folder/'annotations.json',[]) if a['id']==aid),None)
                if not annotation:raise ValueError('Annotation not found')
                path=folder/annotation['image']
                if path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()) or path.suffix.lower() not in ('.png','.jpg','.jpeg'):raise ValueError('Invalid annotation image')
                self.file(path);return
            if p=='/api/recognition/status':
                self.json(lab.read(lab.DATA/'recognition/status.json',dict(phase='starting')));return
            if p=='/api/recognition/proposals':
                from recognition_review import proposals
                self.json(proposals(q['id'][0],int(q.get('after',['-1'])[0])));return
            if p=='/api/live/rf':
                from rf_overlay import snapshot
                self.json(snapshot());return
            if p=='/api/live/artifact-status':
                sid=q.get('session',[''])[0]
                if not re.fullmatch(r'[0-9TZ]+-[a-f0-9]{6}',sid):raise ValueError('Invalid session')
                folder=lab.STATION/'sessions'/sid;manifest=lab.read(folder/'manifest.json',{});buffer=lab.read(folder/'buffer-state.json',{})
                self.json(dict(state=manifest.get('state','missing'),assembly=buffer.get('state'),playback=manifest.get('video_playback',{}).get('state'),available={name:(folder/name).is_file() for name in ('video.mkv','video.mp4','rf.jsonl')}));return
            if p=='/api/live/artifact':
                sid=q.get('session',[''])[0];name=q.get('name',[''])[0]
                if not re.fullmatch(r'[0-9TZ]+-[a-f0-9]{6}',sid):raise ValueError('Invalid session')
                if name not in ('video.mkv','video.mp4','rf.jsonl','manifest.json'):raise ValueError('Invalid artifact')
                self.file(lab.STATION/'sessions'/sid/name);return
            if p=='/api/model-publication/status':self.json(PUBLISHER.status() if PUBLISHER else dict(enabled=False,phase='disabled'));return
            if p=='/api/live/capture':self.json(LIVE.capture_status());return
            if p=='/api/live/session':self.json(LIVE.session_status());return
            if p=='/api/live/status':
                self.json(LIVE.state if LIVE else dict(phase='starting'));return
            if p=='/api/live/frame':
                with LIVE.lock:data=LIVE.image;frame_epoch=LIVE.state.get('frame_epoch')
                if not data:self.send_error(503);return
                if q.get('after')==[str(frame_epoch)]:
                    self.send_response(204);self.send_header('Content-Length','0');self.send_header('Cache-Control','no-store');self.end_headers();return
                self.send_response(200);self.send_header('Content-Type','image/jpeg');self.send_header('Content-Length',str(len(data)));self.send_header('X-Frame-Epoch',str(frame_epoch));self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(data);return
            if p=='/api/model-tests':
                from model_tests import state
                self.json(dict(state(lab.DATA),token=TOKEN));return
            if p=='/' and q.get('view')==['test']:
                self.send_response(302);self.send_header('Location','/models');self.send_header('Content-Length','0');self.end_headers();return
            if p=='/api/state' and q.get('video'):
                video=lab.review_video(q['video'][0])
                self.json(dict(token=TOKEN,labels=lab.LABELS,videos=[video] if video else [],
                               model=None,runs=[],free_bytes=shutil.disk_usage(lab.DATA).free));return
            if p=='/api/state':
                videos=lab.library_videos()
                runs=[lab.read(p/'run.json') for p in (lab.DATA/'runs').iterdir() if p.is_dir()]
                self.json(dict(token=TOKEN,publication=PUBLISHER.status() if PUBLISHER else dict(enabled=False),labels=lab.LABELS,videos=sorted(videos,key=lambda v:-v['created']),model=lab.read(lab.DATA/'active-model.json'),runs=sorted(filter(None,runs),key=lambda r:-r['created']),free_bytes=shutil.disk_usage(lab.DATA).free));return
            if p=='/api/video':
                folder=lab.video_path(q['id'][0]);meta=lab.read(folder/'video.json')
                if meta and meta.get('preview_state')=='ready':self.file(folder/'preview.mp4','video/mp4');return
                self.file(folder/'source',meta.get('mime','video/mp4') if meta else None);return
            if p=='/api/frame':
                folder=lab.video_path(q['id'][0]);seconds=float(q.get('time',['0'])[0]);meta=lab.read(folder/'video.json')
                if not meta or not 0<=seconds<meta['duration']:raise ValueError('Invalid video time')
                _,data=lab.frame_at(folder,seconds);self.send_response(200);self.send_header('Content-Type','image/png');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data);return
            if p=='/api/timeline':self.json(lab.timeline(lab.video_path(q['id'][0])));return
            if p=='/api/review-progress':self.json(lab.read(lab.video_path(q['id'][0])/'review-progress.json',dict(state='waiting',completed=0,total=0)));return
            if p.startswith('/results/'):
                relative=unquote(p[len('/results/'):]);path=(lab.DATA/'runs'/relative).resolve()
                if not path.is_relative_to((lab.DATA/'runs').resolve()):raise ValueError('Invalid result path')
                if path.is_dir():
                    files=sorted(path.iterdir());base=p.rstrip('/')+'/'
                    from urllib.parse import quote
                    content=('<!doctype html><meta name="viewport" content="width=device-width"><title>Lab output files</title><style>body{background:#10191e;color:#e8eef0;font:17px system-ui;padding:24px}a{color:#92ded0}li{margin:12px}</style><h1>Output files</h1><ul>'+''.join('<li><a href="'+base+quote(v.name)+('/' if v.is_dir() else '')+'">'+html.escape(v.name)+('/' if v.is_dir() else '')+'</a></li>' for v in files)+'</ul>').encode()
                    self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Content-Length',str(len(content)));self.end_headers();self.wfile.write(content);return
                self.file(path);return
            names={'/drive-storage.js': 'drive-storage.js', '/air-traffic.js': 'air-traffic.js', '/air-traffic.css': 'air-traffic.css', '/model-inspector.css': 'model-inspector.css', '/model-inspector.js': 'model-inspector.js', '/model-score-history.js': 'model-score-history.js', '/starpeople-mark.png': 'starpeople-mark.png', '/favicon.png': 'favicon.png', '/rf-experiment.js': 'rf-experiment.js', '/rf-experiment.css': 'rf-experiment.css', '/review-filters.js': 'review-filters.js', '/review-filters.css': 'review-filters.css', '/ce5.js': 'ce5.js', '/models': 'models.html', '/models.js': 'models.js', '/models.css': 'models.css', '/models-data.js': 'models-data.js', '/test-model': 'model-tests.html', '/model-tests.js': 'model-tests.js', '/ufo-engraving.png': 'ufo-engraving.png', '/metrics': 'observation-metrics.html', '/observation-metrics.js': 'observation-metrics.js', '/observation-metrics.css': 'observation-metrics.css', '/metrics.js': 'metrics.js', '/label-videos': 'label-videos.html', '/detections.js': 'detections.js', '/label-videos.js': 'label-videos.js', '/app-shell.js': 'app-shell.js', '/app-shell.css': 'app-shell.css', '/email-review': 'email-review.html', '/email-review.js': 'email-review.js', '/labels': 'labels.html', '/labels.js': 'labels.js', '/': 'index.html', '/events': 'events.html', '/events.js': 'events.js', '/tracks': 'tracks.html', '/tracks.js': 'tracks.js', '/app.js': 'app.js', '/style.css': 'style.css', '/formation-overlay.js': 'formation-overlay.js'}
            names.update({name:name.lstrip('/') for name in ['/fonts/IBMPlexMono-Regular.woff2', '/fonts/IBMPlexMono-SemiBold.woff2', '/fonts/IBMPlexMono-Bold.woff2']})
            if p in names:self.file(lab.ROOT/'static'/names[p]);return
            self.send_error(404)
        except (BrokenPipeError,ConnectionResetError):pass
        except Exception as e:self.json(dict(error=str(e)),400)
    def do_POST(self):
        folder=None
        try:
            origin=self.headers.get('Origin')
            if self.headers.get('X-Lab-Token')!=TOKEN or (origin and urlsplit(origin).netloc!=self.headers.get('Host')):self.json(dict(error='Reload this page to reconnect securely.'),403);return
            p=urlsplit(self.path);length=int(self.headers.get('Content-Length','0'))
            if (lab.DATA.parent/'.catalog-standby-id').is_file() and p.path in {
                    '/api/upload','/api/train','/api/training-control/start','/api/test','/api/model-tests',
                    '/api/backlog/clear','/api/email-review/delete','/api/omit','/api/objects/omit'}:
                self.json(dict(error='This operation requires the field media volume.'),503);return
            if p.path=='/api/model-activate':
                if not 0<length<=4096:raise ValueError('Invalid model activation request')
                from model_activation import request
                self.json(request(lab.DATA,json.loads(self.rfile.read(length))),202);return
            if p.path=='/api/air-traffic/settings':
                if not 0<length<=2048:raise ValueError('Invalid settings request')
                import air_traffic
                self.json(air_traffic.save_settings(lab.DATA.parent,json.loads(self.rfile.read(length))));return

            if p.path in ('/api/model-settings','/api/detection-settings','/api/detection-preview','/api/model-decision-preview','/api/model-decision-preview/review'):
                if length>1024*1024:raise ValueError('Request too large')
                value=json.loads(self.rfile.read(length))
                if p.path=='/api/model-settings':
                    import model_settings
                    result=model_settings.update(lab.DATA,value)
                elif p.path=='/api/detection-settings':
                    import detection_settings
                    result=detection_settings.update(lab.DATA,value)
                elif p.path=='/api/detection-preview':
                    import detection_preview
                    result=detection_preview.request(lab.DATA,value)
                elif p.path=='/api/model-decision-preview':
                    import model_decision_preview
                    result=model_decision_preview.preview(lab.DATA,value)
                else:
                    from review_preview import save_correction
                    result=save_correction(lab.DATA,value)
                self.json(result);return
            if p.path=='/api/backlog/clear':
                if length>1024:raise ValueError('Request too large')
                if length:self.rfile.read(length)
                from backlog_control import start
                self.json(start());return
            if p.path=='/api/upload':
                if length<=0 or length>30*1024**3:raise ValueError('Choose a video smaller than 30 GiB')
                lab.space_check(length);name=parse_qs(p.query).get('name',['video.mp4'])[0]
                suffix=lab.Path(name).suffix.lower()
                if suffix not in ('.mp4','.mov','.mkv','.webm','.avi','.m4v','.mts'):raise ValueError('Unsupported video extension')
                vid=uuid.uuid4().hex;folder=lab.video_path(vid);folder.mkdir();remaining=length;digest=lab.hashlib.sha256()
                self.connection.settimeout(180)
                with (folder/'upload.part').open('wb') as f:
                    while remaining:
                        lab.space_check();data=self.rfile.read(min(1024*1024,remaining))
                        if not data:raise ValueError('Upload interrupted')
                        f.write(data);digest.update(data);remaining-=len(data)
                existing=lab.find_video_by_sha(digest.hexdigest())
                if existing and (lab.video_path(existing['id'])/'source').is_file():
                    shutil.rmtree(folder);folder=None
                    canonical=next(v for v in lab.library_videos() if v['id']==existing['id'])
                    self.json(dict(**canonical,duplicate=True));return
                (folder/'upload.part').rename(folder/'source');meta=lab.probe(folder/'source')
                if meta['duration']<=0:raise ValueError('Video duration unavailable')
                meta.update(id=vid,name=lab.Path(name).name,created=time.time(),bytes=length,sha256=digest.hexdigest(),mime=mimetypes.guess_type(name)[0] or 'video/mp4')
                needs_preview=not (suffix in ('.mp4','.m4v','.mov') and meta['codec']=='h264')
                if needs_preview:meta['preview_state']='preparing'
                lab.save(folder/'video.json',meta)
                if needs_preview:threading.Thread(target=lab.prepare_preview,args=(folder,),daemon=True).start()
                folder=None;self.json(meta);return
            if length>1024*1024:raise ValueError('Request too large')
            value=json.loads(self.rfile.read(length) or '{}')
            if p.path=='/api/hq/reviews':
                from hq_sync import apply_reviews
                self.json(apply_reviews(lab.DATA,value));return
            if p.path=='/api/settings':
                from station_settings import update
                self.json(update(lab.DATA.parent,value));return
            if p.path in ('/api/rf/setup','/api/rf/arm','/api/rf/disarm','/api/rf/heartbeat','/api/rf/transmit'):
                from rf_transmit import controller
                rf=controller(lab.DATA.parent)
                actions={'/api/rf/setup':rf.save,'/api/rf/arm':rf.arm,'/api/rf/heartbeat':rf.heartbeat,'/api/rf/transmit':rf.send}
                self.json(rf.disarm() if p.path=='/api/rf/disarm' else actions[p.path](value));return
            if p.path=='/api/rf/experiment':
                from rf_transmit import controller
                if value.get('action','preview')!='preview':raise ValueError('Use the explicitly armed transmit control.')
                self.json(controller(lab.DATA.parent).preview(value));return
            if p.path=='/api/email-review/formation':
                from formation_overlay import submit
                self.json(submit(lab.DATA,value));return
            if p.path=='/api/email-review/tags':
                from video_tags import save
                self.json(save(lab.DATA,value));return
            if p.path=='/api/ce5':
                from ce5_audio import player
                self.json(player(lab.DATA.parent).set(value.get('enabled')));return
            if p.path=='/api/email-review/trim':
                from video_trim import save
                from starred_trim import binding,save as save_starred
                key=value.get('id','');asset=value.get('asset','review.mp4')
                self.json(save_starred(lab.DATA,key,asset,value) if binding(lab.DATA,key,asset) else save(lab.DATA,value));return
            if p.path=='/api/email-review/finish':
                from email_review import finish_review
                self.json(finish_review(lab.DATA,value));return
            if p.path=='/api/email-review/delete':
                from email_review import remove_review
                self.json(remove_review(lab.DATA,value));return
            if p.path=='/api/email-review/save':
                from email_review import save_review
                self.json(save_review(lab.DATA,value));return
            if p.path=='/api/live/pause':
                try:result=LIVE.pause_capture(value)
                except ConnectionError as error:self.json(dict(error=str(error)),503);return
                self.json(result);return
            if p.path=='/api/live/start':self.json(LIVE.manual_start(value));return
            if p.path=='/api/live/stop':self.json(LIVE.manual_stop(value));return
            if p.path=='/api/live/configure':self.json(LIVE.configure(value));return
            if p.path=='/api/omit':
                target=lab.video_path(value['id']);meta=lab.read(target/'video.json')
                if not meta:raise ValueError('Video not found')
                excluded=dict(excluded=True,omitted_at=time.time());lab.save(target/'training-excluded.json',excluded)
                if meta.get('sha256'):
                    with lab.LOCK:
                        omitted=lab.read(lab.DATA/'omitted-videos.json',{});omitted[meta['sha256']]=excluded;lab.save(lab.DATA/'omitted-videos.json',omitted)
                self.json(excluded);return
            if p.path=='/api/tracks/link':
                from track_review import link
                result=link(value['id'],value['annotations'])
                if value.get('train'):
                    try:
                        with lab.LOCK:model=lab.train()
                        result.update(model_id=model['id'],temporal_windows=model.get('temporal',{}).get('windows',0))
                    except Exception as exc:result['training_error']=str(exc)
                self.json(result);return
            if p.path=='/api/training-control/start':
                from auto_training.manual_training import Control
                self.json(Control().request(value.get("ranking_measure","false_positive_rate")));return
            if p.path=='/api/objects/pin':
                from review_pins import update
                self.json(update(lab.DATA,value));return
            if p.path=='/api/objects/star':
                from detection_actions import set_star
                self.json(set_star(lab.DATA,value));return
            if p.path=='/api/objects/omit':
                from object_omission import omit
                self.json(omit(lab.DATA,value));return
            if p.path=='/api/objects/lease':
                from label_queue import renew_review_leases
                self.json(renew_review_leases(lab.DATA,value));return
            if p.path=='/api/objects/label-receipts':
                from review_receipts import split
                items=value.get('items')
                if not isinstance(items,list) or not 1<=len(items)<=100 or any(not isinstance(i,dict) for i in items):
                    raise ValueError('Choose between 1 and 100 label receipts')
                cutoff=lab.read(lab.DATA/'review-pending-reset.json',{}).get('epoch',0)
                confirmed,_=split(lab.DATA,items,cutoff)
                self.json(dict(results=confirmed));return
            if p.path=='/api/objects/labels':
                from detection_library import label_batch
                self.json(label_batch(lab.DATA,value));return
            if p.path=='/api/objects/label':
                from detection_library import label
                self.json(label(lab.DATA,value));return
            if p.path=='/api/label-queue/status':
                from label_queue import review_status
                self.json(review_status(lab.DATA,value.get('items')));return
            if p.path=='/api/label-queue/label':
                from label_queue import label
                self.json(label(lab.DATA,value));return
            if p.path=='/api/review':
                review=lab.complete_review(value['id'],value.get('targets',[]),value.get('no_target',False),value if value.get('bounds') else None)
                self.json(dict(**review,annotations=lab.read(lab.video_path(value['id'])/'annotations.json',[])));return
            if p.path=='/api/annotate':self.json(dict(annotations=lab.annotate(value['id'],value['time'],value['bounds'],value['label'])));return
            if p.path=='/api/delete-annotation':
                from labeled_frames import remove
                self.json(remove(value['id'],value['annotation']));return
            if p.path=='/api/train':
                with lab.LOCK:model=lab.train()
                self.json(model);return
            if p.path=='/api/model-tests':
                from model_tests import request
                self.json(request(lab.DATA,value.get('model_id'),value.get('benchmark_id')));return
            if p.path=='/api/test':self.json(dict(id=lab.start_run(value['id'],value.get('threshold',.85),value.get('labels',['anomalous']))));return
            self.send_error(404)
        except (BrokenPipeError,ConnectionResetError):pass
        except Exception as e:self.json(dict(error=str(e)),400)
        finally:
            if folder:shutil.rmtree(folder,ignore_errors=True)

if __name__=='__main__':
    from ce5_audio import ce5_history
    threading.Thread(target=ce5_history.monitor_coverage,args=(lab.DATA.parent,),daemon=True).start()
    if not (lab.DATA.parent/'.catalog-standby-id').is_file():
        from archive_exports import watch as watch_archive
        threading.Thread(target=watch_archive,daemon=True).start()
        from provisional_queue import watch as watch_provisional
        threading.Thread(target=watch_provisional,daemon=True).start()
        from station_intake import watch_station
        threading.Thread(target=watch_station,daemon=True).start()
        for p in (lab.DATA/'runs').glob('*/run.json'):
            r=lab.read(p,{})
            if not r.get('detached') and r.get('state') not in ('complete','failed'):r.update(state='failed',error='App restarted before this run finished. Start another test.');lab.save(p,r)
        threading.Thread(target=lab.watch_training_folder,daemon=True).start()
        from review_prewarm import watch as warm_review_clips
        threading.Thread(target=warm_review_clips,args=(lab.DATA,),daemon=True).start()
        from model_publisher import ModelPublisher
        PUBLISHER=ModelPublisher()
    if os.environ.get('UAP_LAB_LIVE','1')=='1':
        from live_monitor import LiveMonitor
        LIVE=LiveMonitor()
    port=int(os.environ.get('UAP_LAB_PORT','8091'));print(f'UAP training lab listening on {port}',flush=True)
    StationHTTPServer((os.environ.get('UAP_LAB_BIND','0.0.0.0'),port),Handler).serve_forever()
