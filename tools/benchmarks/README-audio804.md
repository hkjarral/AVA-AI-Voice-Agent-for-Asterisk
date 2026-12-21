Offline v8.0.4 performance checks

Copy this checkout and an unmodified feeda17a `src/audio/resampler.py` to an
isolated worker. No git installation/history is needed on the worker. Use its
existing Python environment with project requirements installed, from repo root:

    PYTHONPATH=. python tools/benchmarks/audio804.py --baseline /tmp/baseline-resampler.py
    LOG_LEVEL=INFO PYTHONPATH=. python tools/benchmarks/provider_debug804.py

Neither script opens services, devices, sockets or production state. Resampler
checks include extremes, variable/empty frames, reset history and rate changes.
The DEBUG benchmark extracts the actual encoder and removes only the guards for
its paired baseline. It uses real configured structlog processors with a null
stdlib handler, so this measures CPU work rather than disk/network I/O. Both
benchmarks reverse paired order. Timers report microseconds per frame; resampler
uses wall time and encoder uses process CPU. These do not establish live call
capacity, caller latency, or transport deadline success. DEBUG output remains
expensive and should stay targeted. Existing redaction/correlation processors
remain unchanged; the guards precede event preparation only.

Historical evidence was reviewed from the FreePBX17 evidence archive README:
its source was e014bb3d and synthetic timing does not establish live capacity.
Use these drivers to refresh measurements on the actual target host.

Local descriptive run (paired medians, not FreePBX): resampler wall time
6.7441 -> 5.4791 us/frame; 2400 equivalence comparisons passed. Encoder CPU
INFO 8k: 6.0575 -> 1.395; INFO 16k: 15.8325 -> 7.75 us/frame.
DEBUG 8k: 1350.8525 -> 1369.645; DEBUG 16k: 2006.655 -> 2160.9275.
DEBUG guards therefore have a measurable enabled-level cost in this run;
they do not make continuously enabled per-frame DEBUG suitable for calls.
