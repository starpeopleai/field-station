import base64
import io
import runpy
import unittest
from pathlib import Path

from PIL import Image

from broadcast_rf import SpectrumOverlay


class WaterfallMeasurementTests(unittest.TestCase):
    def test_reported_fft_spacing_covers_exactly_27_chunks(self):
        logger = Path(__file__).resolve().parents[1] / 'signals' / 'signal-logger.py'
        capture = runpy.run_path(str(logger))['SweepWaterfall'](1525000000, 100000, 1350)
        for chunk in range(27):
            capture.add('2026-11-28 14:00:00.000000', 1525000000 + chunk * 5000000,
                        98039.22, [-60.0] * 51)
        self.assertEqual(capture.bins, 1377)
        self.assertEqual(list(capture.pixels), [128] * 1377)

    def test_single_peak_does_not_fill_the_whole_frequency_or_time_footprint(self):
        # Stagger one narrow bright cell per column. Nearest sampling misses most.
        end = 540 * 300
        image = Image.new('L', (1378, 576), 1)
        image.paste(255, (0, 0, 1, 576))
        for column in range(228):
            left = (2 * column + 1) * 1377 // (2 * 228)
            image.putpixel((left + 1, 12 + column % 2), 255)
        encoded = io.BytesIO()
        image.save(encoded, format='PNG')
        overlay = SpectrumOverlay.__new__(SpectrumOverlay)
        overlay.ingest_sweeps({'display': {'end_slot': end, 'png': base64.b64encode(encoded.getvalue())}})
        plot = overlay.scroll_frame((255, 255, 255, 255), end / 9 + 2.2, (230, 213))
        alpha = plot.getchannel('A')
        for x in range(2, 230):
            self.assertGreater(alpha.crop((x, 0, x + 1, 213)).getextrema()[1], 0)
            self.assertLess(alpha.crop((x, 0, x + 1, 213)).getextrema()[1], 100)
        self.assertEqual(alpha.crop((2, 14, 230, 213)).getextrema(), (0, 0))
        self.assertEqual(alpha.crop((0, 0, 2, 213)).getextrema(), (0, 0))
