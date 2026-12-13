# Optional exact tracking helpers

Use the same standard macOS CPython interpreter as recognition. The build requires clang and Python headers. It targets the interpreter's current arm64 or x86_64 architecture. No build is required for the NumPy tracker.

From the repository root, with the recognition environment activated, run

```sh
python3 uap-lab/recognition/build_native_tracks.py
PYTHONPATH=uap-lab:uap-lab/recognition:capture-station:field-archive \
  python3 -m unittest discover -s uap-lab/recognition -p 'test_*.py'
```

The build places two dynamic libraries and an ABI-specific extension beside the module. Rebuild in a clean checkout after changing interpreter or native code. Use a new interpreter to check the loaded functions.

```sh
PYTHONPATH=uap-lab/recognition python3 -c 'import native_tracks as t; assert t.nearby and t.reduce_pairs and t._prepare_rows'
```

- The sorted search bounds candidate pairs by predicted horizontal position. The tracker recomputes the original NumPy distance and gate. A full output tile is retried at a larger capacity before any pair is consumed. Without the sweep, for small products or for more than a million tracks, the tracker evaluates the original NumPy tiles.
- The reducer keeps the two lowest costs in each direction across tiles. Forward ties use lexical track keys. Reverse ties use box indices. Without the reducer, sorted lists implement the same ambiguity test.
- The CPython writer converts 128 through 65,536 current records in insertion order. It holds no previous snapshot. Unsupported rows, missing extension or a failed matrix allocation take the complete list conversion path. These cutoffs never limit observations.
- Tests build disposable copies on supported systems to check actual helper combinations. They also exercise the module as installed, so run the suite in a fresh checkout first for the unbuilt path.

For rollback, use the previous source revision in a clean checkout and a fresh process. To disable only native acceleration, move the generated track_sweep.dylib, track_two.dylib and _direct_rows extension outside the module directory and start a new interpreter. Verify with

```sh
PYTHONPATH=uap-lab/recognition python3 -c 'import native_tracks as t; assert t.nearby is t.reduce_pairs is t._prepare_rows is None'
```

The checkpoint format, constructor gap and ordered track dictionary are unchanged.
