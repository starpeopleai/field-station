"""Spectrum from ten sequential, guarded IQ captures of the L-band antenna."""
import base64
from collections import deque
import io
import json
import subprocess
import time

import numpy as np
from PIL import Image

LOW, HIGH, STEP = 1525000000, 1660000000, 13500000
RATE, FFT, SETTLE = 20000000, 4096, 200000
LEVELS = [-86, -55]
AVERAGES = round(RATE / FFT / 9 / 0.7)
HOP = int(RATE / 9 / AVERAGES)
SAMPLES = SETTLE + AVERAGES * HOP + FFT
WINDOW = np.hamming(FFT).astype(np.float32)
# Keep the center 13.5 MHz of each 20 MHz capture, away from the filter edges.
FREQ = (np.arange(FFT) - FFT//2) * RATE / FFT
CHANNEL = np.floor((FREQ + STEP/2) / 25000).astype(int)
# Omit the zero-IF spur and its immediate FFT neighbors at each tuning center.
VALID = (CHANNEL >= 0) & (CHANNEL < 540) & (np.abs(FREQ) > 2*RATE/FFT)
COUNTS = np.bincount(CHANNEL[VALID], minlength=540)


def spectrum(iq):
    samples = np.frombuffer(iq, dtype=np.int8, count=SAMPLES*2).astype(np.float32)/128
    windows = np.lib.stride_tricks.sliding_window_view(samples.view(np.complex64)[SETTLE:], FFT)
    frames = windows[HOP:AVERAGES*HOP+1:HOP]
    energy = np.abs(np.fft.fft(frames * WINDOW))**2
    return np.fft.fftshift(energy.mean(axis=0))


def channels(power):
    return np.bincount(CHANNEL[VALID], weights=power[VALID], minlength=540)/COUNTS


def db(power):
    return 10*np.log10(np.maximum(power, 1e-30))-70


def run(logger, accumulator, minute):
    history = deque(maxlen=576)
    path = logger.args.output/'waterfall.json'
    try:
        prior = json.loads(path.read_text())['display']
        if prior.get('mode') == 'iq_survey' and time.time()-prior['stamps'][0]<10:
            with Image.open(io.BytesIO(base64.b64decode(prior['png']))) as image:
                for stamp,row in zip(prior['stamps'],np.array(image)[:,1:]):
                    if prior['levels_db'] != LEVELS:
                        lo,hi=prior['levels_db']
                        measured=lo+(row.astype(float)-1)*(hi-lo)/254
                        row=(1+np.rint(254*np.clip((measured-LEVELS[0])/(LEVELS[1]-LEVELS[0]),0,1))).astype(np.uint8)
                    history.append((stamp,row))
    except (OSError,ValueError,KeyError,IndexError,TypeError):
        pass
    while not logger.stop:
        started = time.time()
        portions, tiles, log_rows = [], [], []
        for low in range(LOW,HIGH,STEP):
            if logger.stop:
                break
            center = low + STEP//2
            command = ['hackrf_transfer','-d',logger.args.serial,'-r','-','-f',str(center),
                       '-s',str(RATE),'-b','15000000','-l',str(logger.args.lna_gain),
                       '-g',str(logger.args.vga_gain),'-a',str(int(logger.args.amp)),'-n',str(SAMPLES)]
            with subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
                logger.process = proc
                try:
                    iq,error = proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
                    raise
                finally:
                    logger.process = None
            if logger.stop:
                break
            if proc.returncode or len(iq)!=SAMPLES*2:
                raise OSError(f'Incomplete IQ capture at {center} Hz: {error[-250:]!r}')
            tiles.append(time.time())
            portions.append(channels(spectrum(iq)))
            # Preserve the RF logger's Hann FFT and relative power convention.
            z = (np.frombuffer(iq,dtype=np.int8).astype(np.float32)/128).view(np.complex64)
            frames = np.lib.stride_tricks.sliding_window_view(z[SETTLE:],200)[::20000]
            window = np.hanning(200)
            spectrum_log = np.fft.fftshift(np.fft.fft(frames*window,axis=1),axes=1)/200
            log_rows.append(10*np.log10(np.maximum(np.abs(spectrum_log[:,33:168])**2,1e-30)))
        if len(portions)!=10:
            break
        end = tiles[-1]
        power = np.concatenate(portions)
        values = db(power)
        packed = (1+np.rint(254*np.clip((values-LEVELS[0])/(LEVELS[1]-LEVELS[0]),0,1))).astype(np.uint8)
        history.appendleft((end,packed))
        pixels = np.stack([row for _,row in history])
        output = io.BytesIO()
        Image.fromarray(np.pad(pixels,((0,0),(1,0)),constant_values=255)).save(output,format='PNG',compress_level=1)
        display = dict(mode='iq_survey',end_slot=round(end*1000),levels_db=LEVELS,
                       stamps=[stamp for stamp,_ in history],png=base64.b64encode(output.getvalue()).decode())
        batch = dict(timestamp=end,scan_started=started,tile_completed=tiles,low_hz=LOW,
                     bin_width_hz=25000,bins=len(values),display=display,
                     spectrum_f32=base64.b64encode(values.astype('<f4').tobytes()).decode())
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(batch,separators=(',',':')))
        tmp.replace(path)
        now = minute()
        if now!=logger.accumulator.minute:
            logger.flush()
            logger.accumulator=accumulator(now,LOW,HIGH,logger.args.bin_width)
        for tile_index, measurements in enumerate(log_rows):
            low = LOW+tile_index*STEP
            for row in measurements:
                logger.accumulator.add(low,logger.args.bin_width,row.tolist())
                logger.live.add(low,logger.args.bin_width,row.tolist())
        logger.publish_live()
    logger.flush()
    return 0
