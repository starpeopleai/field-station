"""OpenWebRX spectrum-only adapter for the field station's measured panorama."""
from collections import deque
import base64
import json
import threading
from urllib.request import urlopen
from owrx.source import SdrSource, SdrSourceState


class FieldSpectrumSource(SdrSource):
    def onPropertyChange(self, changes):
        pass

    def start(self):
        if self.monitor is not None:
            return
        self.history = deque(maxlen=120)
        self.finished = threading.Event()
        self.monitor = threading.Thread(target=self.forward,daemon=True)
        self.monitor.start()
        self.setState(SdrSourceState.RUNNING)

    def forward(self):
        last = 0
        while not self.finished.is_set():
            try:
                with urlopen('http://host.lima.internal:8091/api/live/rf',timeout=3) as response:
                    row = json.load(response)['receivers']['narrow']['sweeps']
                if row['timestamp'] > last and row['low_hz']==1525000000 and row['bins']==5400:
                    data = base64.b64decode(row['spectrum_f32'],validate=True)
                    if len(data)==5400*4:
                        with self.spectrumLock:
                            self.history.append(data)
                            self.writeSpectrumData(data)
                        last = row['timestamp']
            except (OSError,KeyError,ValueError,TypeError):
                pass
            self.finished.wait(.3)

    def stop(self):
        if self.monitor:
            self.finished.set()
            self.monitor.join(5)
            self.monitor = None
            self.setState(SdrSourceState.STOPPED)

    def addSpectrumClient(self, client):
        with self.spectrumLock:
            if client not in self.spectrumClients:
                for data in self.history:
                    client.write_spectrum_data(data)
                self.spectrumClients.append(client)

    def removeSpectrumClient(self, client):
        if client in self.spectrumClients:
            self.spectrumClients.remove(client)
