"""Install the spectrum-only adapter into the station's existing OpenWebRX 1.2 container."""
import json
from pathlib import Path
import subprocess
import tempfile

DOCKER = ['/opt/homebrew/bin/docker','--context','colima-owrx']
CONTAINER = 'owrx-reference'

def docker(*args):
    subprocess.run(DOCKER+list(args),check=True)

def install():
    base = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as temp:
        stage = Path(temp)
        def fetch(name):
            dest = stage/Path(name).name
            docker('cp',CONTAINER+':'+name,str(dest))
            return dest
        def put(src,name):
            docker('cp',str(src),CONTAINER+':'+name)
        sdr='/opt/openwebrx/owrx/sdr.py'
        conn='/opt/openwebrx/owrx/connection.py'
        settings='/var/lib/openwebrx/settings.json'
        edits={}
        for name,old,new in [
            (sdr,'        featureDetector = FeatureDetector()', '        if value["type"] == "field_spectrum":\n            return True\n        featureDetector = FeatureDetector()'),
            (conn,'        self.getDsp().setProperties(self.connectionProperties)\n        self.stack.replaceLayer','        if self.sdr.getProps()["type"] != "field_spectrum":\n            self.getDsp().setProperties(self.connectionProperties)\n        self.stack.replaceLayer'),
            (conn,'    def getDsp(self):\n','    def getDsp(self):\n        if self.sdr is not None and self.sdr.getProps()["type"] == "field_spectrum":\n            return None\n')]:
            if name not in edits:
                edits[name]=fetch(name).read_text()
            if new not in edits[name]:
                if edits[name].count(old)!=1:raise RuntimeError('Unexpected OpenWebRX version: '+name)
                edits[name]=edits[name].replace(old,new)
        for name,source in edits.items():
            compile(source,name,'exec')
        config=fetch(settings)
        cfg=json.loads(config.read_text())
        cfg.update(photo_title='Field station L-band survey',receiver_gps={'lat':37.5,'lon':-122.3},receiver_name='Starpeople field station | Live L-band panorama',
                   fft_size=5400,fft_compression='none',waterfall_levels={'min':-86,'max':-55},
                   sdrs={'antenna':{'name':'Antenna survey · spectrum only','type':'field_spectrum','always-on':True,
                         'profiles':{'full':{'name':'1525–1660 MHz live','center_freq':1592500000,
                            'start_freq':1592500000,'start_mod':'nfm','samp_rate':135000000}}}})
        config.write_text(json.dumps(cfg))
        put(base/'field_spectrum.py','/opt/openwebrx/owrx/source/field_spectrum.py')
        for name,source in edits.items():
            p=stage/Path(name).name;p.write_text(source);put(p,name)
        put(config,settings)
        # Disable the obsolete demo file reader if the previous installation had one.
        docker('exec',CONTAINER,'sh','-c','if test -f /etc/cont-init.d/90-replay-source; then mv /etc/cont-init.d/90-replay-source /tmp/disabled-replay-init; fi')
        docker('restart',CONTAINER)

if __name__=='__main__':
    install()
