"""Exact tracking with independently optional helpers. All inputs are synthetic."""
from contextlib import ExitStack
import copy
import importlib.util
import json
import math
import platform
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path
from unittest.mock import patch

import numpy as np
import native_tracks
from native_tracks_reference import NativeTracks as Reference

ROOT = Path(__file__).resolve().parent
HELPERS = {"nearby": "track_sweep.dylib", "reduce_pairs": "track_two.dylib",
           "_prepare_rows": "_direct_rows" + EXTENSION_SUFFIXES[0]}


def load(directory):
    spec = importlib.util.spec_from_file_location("tracker", directory / "native_tracks.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def exercise(test, module, frames, gap=.15, restore=False):
    tracks = [cls("synthetic", max_gap=gap) for cls in (Reference, module.NativeTracks)]
    for tr in tracks:
        tr.serial = 99999995
    for index, (seq, pts, boxes) in enumerate(frames):
        results = [tr.update(seq, pts, copy.deepcopy(boxes)) for tr in tracks]
        test.assertEqual(*results)
        test.assertEqual(*(vars(tr) for tr in tracks))
        test.assertEqual(*(list(tr.tracks) for tr in tracks))
        if index == 0 and restore:
            for i, tr in enumerate(tracks):
                # Restore the same checkpoint fields as the recognition service.
                fresh = type(tr)("synthetic", max_gap=gap)
                fresh.last_sequence, fresh.last_pts, fresh.serial = seq, pts, tr.serial
                fresh.tracks = json.loads(json.dumps(dict(reversed(list(tr.tracks.items())))))
                first = next(iter(fresh.tracks.values()))
                first["temporal_history"].append({"time": pts})
                first["vx"] = -1200.
                first["box"][2] = 7
                tracks[i] = fresh
    return results[1]


def scattered(n):
    return [[(i % 20) * 80, (i // 20) * 80, 4, 4] for i in range(n)]


class StateTests(unittest.TestCase):
    def test_lone_target_skips_pair_tiles_until_another_track_competes(self):
        frames = [(0, 0., [[100, 50, 8, 8]]),
                  (1, .025, [[124, 50, 8, 8]]),  # Inclusive 24px gate.
                  (2, .05, []),
                  (3, .075, [[172, 50, 8, 8]]),
                  (4, .1, [[500, 50, 8, 8]]),  # New track, old one still active.
                  (5, .125, [[501, 50, 8, 8]])]
        with patch.object(native_tracks, "_tile_pairs", wraps=native_tracks._tile_pairs) as tiles:
            rows = exercise(self, native_tracks, frames)
            self.assertEqual(rows[0]["first_sequence"], 4)
            tiles.assert_called_once()
            self.assertEqual(tiles.call_args.args[0].shape, (1, 2))

    def test_lone_target_restored_velocity_cap_and_expiry(self):
        # Restored vx=-1200 predicts x=350 at .125s. Allow 24 + 80 pixels.
        for x in (math.nextafter(454., 0.), 454., math.nextafter(454., 455.)):
            frames = [(0, 0., [[500, 20, 8, 8]]), (1, .125, [[x, 20, 8, 8]])]
            rows = exercise(self, native_tracks, frames, gap=.125, restore=True)
            self.assertEqual(rows[0]["observation_count"], 2 if x <= 454 else 1)
        frames = [(0, 0., [[500, 20, 8, 8]]),
                  (1, math.nextafter(.125, 1.), [[350, 20, 8, 8]])]
        self.assertEqual(exercise(self, native_tracks, frames, gap=.125, restore=True)[0]["first_sequence"], 1)

    def test_lone_target_uses_numpy_rounding_at_diagonal_gate(self):
        # math.hypot can round to the opposite side of the inclusive gate.
        dx, dy = 7., 22.956480566497994
        expected = np.hypot(np.array([[dx]]), np.array([[dy]]))[0, 0] <= 24
        tracker = native_tracks.NativeTracks("synthetic")
        tracker.update(0, 0., [[0, 0, 4, 4]])
        row, = tracker.update(1, .01, [[dx, dy, 4, 4]])
        self.assertEqual(row["first_sequence"], 0 if expected else 1)

    def test_numpy_batches_only_admitted_pairs_within_each_tile(self):
        # One possible match per box, exactly at the inclusive 24px gate.
        # The last tile falls just below or exactly on the batching cutoff.
        for tail in (11, 12):
            before = scattered(64 + tail)
            after = [[x + 24, y, w, h] for x, y, w, h in before]
            frames = [(0, 0., before), (1, 1001/60000, after), (2, 2002/60000, [])]
            with self.subTest(tail=tail), patch.object(native_tracks, "nearby", None), \
                    patch.object(np, "divide", wraps=np.divide) as divide:
                exercise(self, native_tracks, frames)
                sizes = [call.args[0].size for call in divide.call_args_list]
                self.assertEqual(sizes, [64] if tail == 11 else [64, 12])

    def test_batched_costs_preserve_reverse_margin_and_order(self):
        # Six tracks, each with two contenders. The closer box comes last.
        # Vary the gate so the exact 0.15 margin occurs at both 9 and 18px.
        before, after = [], []
        for i, size in enumerate((20, 20, 20, 40, 40, 40)):
            x = 100 + 250*i
            before.append([x - size//2, 100 - size//2, size, size])
            dx = (8 + i % 3) * (size//20)
            after.extend([[x + dx - 2, 98, 4, 4], [x - 2, 98, 4, 4]])
        rows = exercise(self, native_tracks, [(0, 0., before), (1, .02, after)])
        self.assertEqual([r["ambiguous_link"] for r in rows],
                         [True, True, False, False, False, False] * 2)

    def test_split_across_tiles_and_next_frame(self):
        boxes = [[12 + 32*(i % 16), 12 + 32*(i // 16), 8, 8] for i in range(256)]
        frames = [(0, 0., [[0, 0, 512, 512]]), (1, 1001/60000, boxes)]
        split = exercise(self, native_tracks, frames)
        self.assertTrue(all(row["ambiguous_link"] for row in split))
        # The old large box remains a candidate, but its ranking must be rebuilt.
        continued = exercise(self, native_tracks, frames + [(2, 2002/60000, [[252, 252, 8, 8]])])
        self.assertEqual(continued[0]["first_sequence"], 0)

    def test_competing_boxes_at_reverse_margin(self):
        # A 20px track gives a 60px gate. The winner comes last, exactly
        # 0.15 ahead at 9px. The second track has two equidistant contenders.
        initial = [[90, 90, 20, 20], [290, 90, 20, 20]]
        for dx in (8, 9, 10):
            boxes = [[98 + dx, 98, 4, 4], [303, 98, 4, 4],
                     [293, 98, 4, 4], [98, 98, 4, 4]]
            rows = exercise(self, native_tracks, [(0, 0., initial), (1, .02, boxes)])
            self.assertEqual([r["ambiguous_link"] for r in rows], [dx < 9, True, True, dx < 9])
            self.assertEqual(rows[-1]["observation_count"], 1 if dx < 9 else 2)

    def test_forward_split_still_competes_in_reverse_ranking(self):
        initial = [[90, 90, 20, 20], [130, 90, 20, 20]]
        boxes = [[118, 98, 4, 4], [84, 98, 4, 4]]
        rows = exercise(self, native_tracks, [(0, 0., initial), (1, .02, boxes)])
        self.assertEqual([r["ambiguous_link"] for r in rows], [True, True])

    def test_expiry_geometry_and_restore(self):
        for delta in (math.nextafter(.125, 0), .125, math.nextafter(.125, 1)):
            for dx in (math.nextafter(24., 0), 24., math.nextafter(24., 25)):
                a = scattered(132)
                b = copy.deepcopy(a)
                b[0][0] += dx
                exercise(self, native_tracks, [(1, 0., a), (2, delta, b), (3, .2, []),
                                                (5, .21, b)], .125, restore=True)

    def test_invalid_order_and_dimensions(self):
        tr = native_tracks.NativeTracks("synthetic")
        tr.update(1, 1., [])
        for seq, pts, boxes in [(1, 2., []), (2, 1., []), (2, 2., [[1, 2, 0, 4]])]:
            with self.assertRaises(ValueError):
                tr.update(seq, pts, boxes)


@unittest.skipUnless(sys.platform == "darwin" and sys.implementation.name == "cpython"
                     and platform.machine() in ("arm64", "x86_64")
                     and not sysconfig.get_config_var("Py_GIL_DISABLED") and shutil.which("clang"),
                     "optional standard macOS CPython build")
class NativeHelpers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.directory = Path(tmp.name)
        for name in ("native_tracks.py", "build_native_tracks.py", "track_sweep.c",
                     "track_two.c", "direct_rows.c"):
            shutil.copyfile(ROOT / name, cls.directory / name)
        subprocess.run([sys.executable, str(cls.directory / "build_native_tracks.py")], check=True)
        cls.module = load(cls.directory)
        for key in HELPERS:
            if getattr(cls.module, key) is None:
                raise AssertionError(key)

    def test_real_import_combinations_and_tile_retry(self):
        # Identical boxes force saturation, repeated costs, ties across tiles
        # and a serial-width transition. Keep one distinct mutual match.
        boxes = [[0, 0, 3, 3] for _ in range(160)] + [[200, 200, 4, 4]]
        for missing in [set(), set(HELPERS), *({k} for k in HELPERS)]:
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as temp:
                d = Path(temp)
                shutil.copyfile(ROOT / "native_tracks.py", d / "native_tracks.py")
                for key, filename in HELPERS.items():
                    if key not in missing:
                        shutil.copyfile(self.directory / filename, d / filename)
                mod = load(d)
                self.assertEqual({k for k in HELPERS if getattr(mod, k) is None}, missing)
                # Observe calls to the real functions, without substituting outputs.
                with ExitStack() as stack:
                    def observe(key):
                        func = getattr(mod, key)
                        if func is not None:
                            return stack.enter_context(patch.object(mod, key, wraps=func))

                    sweep = observe("nearby")
                    reduce = observe("reduce_pairs")
                    write = observe("_prepare_rows")
                    out = exercise(self, mod, [(1, 0., boxes), (2, .02, boxes)])
                    self.assertTrue(out[0]["ambiguous_link"])
                    self.assertEqual(out[-1]["observation_count"], 2)
                    if sweep:
                        caps = [call.args[-3] for call in sweep.call_args_list]
                        self.assertGreater(max(caps), caps[0])
                    if reduce:
                        self.assertEqual(reduce.called, bool(sweep))
                    if write:
                        write.assert_called_once()

    def test_cost_ties_and_margin(self):
        best = self.module._TwoBest(2, ["z", "a", "b"])
        best.add(0, np.array([0, 0, 1, 1], np.int32), np.array([0, 1, 1, 2], np.intp),
                 np.array([0., 0., 0., .15]))
        self.assertEqual(best.finish(0.), ({0: "a"}, set()))
        self.assertEqual(best.finish(.15), ({}, {0, 1}))
        for margin in (math.nextafter(.15, 0), .15, math.nextafter(.15, 1)):
            choice = self.module._TwoBest(1, ["a", "b"])
            choice.add(0, np.array([0, 0], np.int32), np.array([0, 1], np.intp),
                       np.array([0., margin]))
            self.assertEqual(choice.finish(.15), ({}, {0}) if margin < .15 else ({0: "a"}, set()))

    def test_numeric_cutoffs_and_invalid_rows(self):
        row = dict(cx=3.125, cy=1, vx=-0., vy=.1, pts=2., box=[0, 0, 6, 7])
        write = self.module._prepare_rows
        for n in (0, 1, 127, 128, 129, 65535, 65536, 65537):
            dst = np.empty((n, 6))
            ok = write(["k"] * n, [row] * n, self.module._FIELDS, dst)
            self.assertEqual(ok is True, 128 <= n <= 65536)
            if ok:
                self.assertEqual(dst.tobytes(), np.array([3.125, 1., -0., .1, 2., 7.]).tobytes() * n)
        for bad in (dict(row, cx=None), dict(row, cy=np.inf), dict(row, box=[0]), {}):
            self.assertIsNone(write(["k"] * 128, [row] * 127 + [bad], self.module._FIELDS,
                                    np.empty((128, 6))))
        # A tuple box is a valid tracker input outside the native writer's contract.
        boxes = [tuple(b) for b in scattered(140)]
        exercise(self, self.module, [(1, 0., boxes), (2, .02, boxes)])
        for dst in (np.empty((128, 6), np.float32), np.empty((128, 12))[:, ::2]):
            with self.assertRaises((ValueError, BufferError)):
                write(["k"] * 128, [row] * 128, self.module._FIELDS, dst)

    def test_failed_matrix_falls_back_for_the_whole_frame(self):
        boxes = scattered(140)
        frames = [(1, 0., boxes), (2, .02, boxes), (3, .04, boxes)]

        def partial(*args):
            args[-1].fill(np.nan)
            return None

        with patch.object(self.module, "_prepare_rows", side_effect=partial) as write:
            exercise(self, self.module, frames, restore=True)
            self.assertTrue(write.called)
        empty = np.empty
        failures = []

        def allocate(shape, *args, **kwargs):
            if isinstance(shape, tuple) and shape[1:] == (6,):
                failures.append(shape)
                raise MemoryError
            return empty(shape, *args, **kwargs)

        with patch.object(self.module.np, "empty", side_effect=allocate):
            exercise(self, self.module, frames)
        self.assertTrue(failures)
