# Windows phone render: isolated 320-byte candidate (2026-12-02)

## Scope and status

- Base: `09bb1b4`; `main` remains there. After separate user approval,
  candidate code `fed5061` was deployed to Windows/WSL for one 111 comparison.
  The candidate is not promoted to `main`.
- Change only the render request size: 240 to 320 bytes. Capture remains
  960 bytes; read/write queue depths remain eight. No new dependency,
  audio format, wire-protocol version, registration operation or automatic
  hang-up on connection failure.
- The candidate package is built and pinned separately. Building and desk
  testing do not activate it or authorize another real call.

## Observed baseline, not a diagnosis

The one authorized 111 callback on `09bb1b4`
(`run-3d16887c346d7849381bdf35dc09cccd`) reported:

| Measurement | Value |
| --- | ---: |
| Completed render requests | 3205 |
| PCM bytes submitted in those completed requests | 769200 |
| Streaming interval, excluding later cleanup | 32188 ms |
| PCM-equivalent duration at 16 kHz, PCM16 mono | 24.0375 s |
| PCM-equivalent / streaming interval | 74.68% |
| Mean streaming interval per completed request | 10.043 ms |
| Observed empty-queue refills | 0 |
| Maximum write-poll gap | 24 ms |

These are aggregate host observations, not a measurement of the device's
exact completion cadence, actual consumed bytes, remote audibility or
underruns. `write_completed_bytes` counts the submitted buffer capacity of
successfully validated completions, including silence. The accepted
header-size completion convention does not independently prove that every
PCM byte was played. Older v2 results lack the same streaming denominator.

STT was displayed and saved; one history entry was `channel-ended/ended`.
Usage was finished/closed with one Live connection and 32 seconds.
Worker exit 20 and cleanup were confirmed; standby resumed, then was
explicitly stopped with exit 0 and confirmed cleanup.

## Contract check and remaining uncertainty

- `KSSTREAM_HEADER` defines a PCM buffer extent and valid bytes separately
  from any Bluetooth transport packet. It does not establish a mandatory
  7.5 ms request size for this particular HFP driver.
- 320 bytes contains 160 whole PCM16 mono samples, or 10 ms at 16 kHz.
  The existing allocation/alignment checks still apply.
- This render pin has not provided allocator framing. The existing fallback
  uses the capture pin's alignment; that is not proof of the render pin's
  required size. Published pin framing, when available, describes actual
  requirements/preferences and must not be inferred from the mean cadence.
- Therefore 320 bytes is a test hypothesis, not a documented device
  guarantee. No claim of actual rate improvement follows from desk tests.
- At the same queue depth, nominal queued PCM increases from 60 to 80 ms.
  Actual latency and remote playback are unmeasured.

References:

- [KSSTREAM_HEADER](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ks/ns-ks-ksstream_header)
- [KSALLOCATOR_FRAMING](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ks/ns-ks-ksallocator_framing)
- [KSPROPERTY_CONNECTION_ALLOCATORFRAMING](https://learn.microsoft.com/en-us/windows-hardware/drivers/stream/ksproperty-connection-allocatorframing)
- [PortAudio WDM-KS reference implementation](https://github.com/PortAudio/portaudio/blob/v19.7.0/src/hostapi/wdmks/pa_win_wdmks.c)

The public client reference supports the existing raw `DeviceIoControl`
header-buffer placement, not this HFP device's framing or playback guarantees.

## Desk coverage

`tools/windows_phone/check.ps1` builds synthetic executables only and checks:

- Existing 79 media cases and capture/render event wake-up behavior.
- Both 240- and 320-byte requests with completion batches of 1, 3 and 8.
- PCM ordering across queue wraps and 8-to-16 kHz source-frame boundaries.
- Both accepted completion-byte conventions (header size and buffer size).
- Closing clips of 1, 180, 240 and 480 samples: final-write ACK, cancellation,
  no ACK for prime silence, no refill after stop.
- Zero, short and oversized completion counts: no whole-frame ACK or refill.
- Existing peer/protocol tests and synthetic normal reception, >31-second
  reception, remote ending and unconfirmed-stop ownership.

Tests cannot validate the real driver's acceptance or consumption of 320
bytes. A later deployment and at most one additional 111 callback require
separate user confirmation; no real call is part of this desk run.

## Desk results (before deployment)

- MSVC native worker and C# relay compile: PASS; package not activated.
- Candidate source digest and all package asset pins: PASS.
- Full `check.ps1`: PASS, including the two render sizes and existing reception
  scenarios listed above. No phone, registration or paid API was used.
- Patch whitespace validation: PASS.
- Local artifacts:
  `%LOCALAPPDATA%\Temp\opencode\denwamate-activation-20261201\render-320b-20261202\`
  (`package`, `package-build.log`, `desk-run-1.log`).
- At the end of desk testing, installed source/package and the baseline call
  records were unchanged.

## Authorized real comparison

User approval: "反映して1回確認". The normal launcher/server were stopped,
the old source and `inspect.exe` backed up, and candidate source/package
pins verified before restarting through the normal desktop launcher.
Registration identity and existing records were preserved. Exactly one
additional 111 callback was requested.

Candidate run: `run-f1cfa9f93af71d06a406316dc7c8ee25`.

| Measurement | 240 B baseline | 320 B candidate |
| --- | ---: | ---: |
| Completed render requests | 3205 | 2605 |
| PCM bytes in those requests | 769200 | 833600 |
| Streaming interval | 32188 ms | 32679 ms |
| PCM-equivalent duration | 24.0375 s | 26.0500 s |
| PCM-equivalent / streaming interval | 74.68% | 79.71% |
| Mean interval / completed request | 10.043 ms | 12.545 ms |
| Nominal PCM duration / request | 7.5 ms | 10 ms |
| Difference of the preceding two rows | 2.543 ms | 2.545 ms |
| Empty refills observed | 0 | 0 |
| Maximum write-poll gap | 24 ms | 24 ms |

The candidate completed 320-byte requests without a write failure. The
observed ratio increased by about 5.04 percentage points, but did not
track real time. One run per size does not establish a repeatable speed
improvement or remote playback quality. The mean completion interval was
not fixed at 10 ms, contrary to the simple candidate hypothesis.

The approximately 2.54 ms difference per request is an aggregate
calculation, NOT a directly measured fixed driver overhead. Investigate
submission/completion semantics and timing before another size change;
do not infer a device contract or start a sequence of real-call sweeps.

### Reception and stopping evidence

- History increased from 19 to 20 records; new record
  `2ce1e730-d81e-401d-987a-fae3e33e9ca8` is `channel-ended/ended`,
  with no first media diagnostic error.
- Caller and assistant STT text was persisted. The in-call browser display
  was not observed during this result check, because standby was already
  stopped when the user reported completion.
- Usage attempt `f68b1e7d943fb0f11db6816299306d11` is finished/closed,
  one Live connection, 33 seconds. Total attempts: 46.
- Call worker exit 20, cleanup confirmed. The next standby worker
  `run-77848244ab5cfb78a13ca441234c583c` exited 0 with
  `standby-stopped` and confirmed cleanup.
- The browser showed reception ended and its stop button disabled;
  no native worker process remained. No further stop or start was issued.

### Current disposition

The installed runtime remains the 320-byte candidate, with standby stopped.
Both `main` repositories remain `09bb1b4`; no promotion, rollback, extra
call, source-code change or dependency addition was performed after this
comparison. Backup source:
`/home/user/_temp/DenwaMate/render-320b-20261202-before`;
backup executable: the local candidate directory's `windows-before`.
