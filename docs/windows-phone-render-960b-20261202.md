# Windows phone render: 960-byte candidate (2026-12-02)

## Status

- Base: candidate `f79d414` (320-byte render, code `fed5061`). `main` stays
  at `09bb1b4`. Desk-tested and built only; not deployed, no real call.
- Change: render request 320 B to 960 B (30 ms of 16 kHz PCM16 mono) and
  render queue depth 8 to 4 (about 120 ms queued instead of 80 ms). Capture
  960 B x 8 is unchanged. No protocol, dependency or format change.
- `FramingFor` now allocates extra read/write slots by index, because the two
  queue arrays no longer share one type.

## Hypothesis (from three real-call aggregates, not a driver contract)

| Request | PCM per request | Mean completion interval | Difference |
| --- | ---: | ---: | ---: |
| Render 240 B (`run-3d16887c...`) | 7.5 ms | 10.04 ms | 2.54 ms |
| Render 320 B (`run-f1cfa9f9...`) | 10 ms | 12.54 ms | 2.54 ms |
| Capture 960 B (`run-f1cfa9f9...`) | 30 ms | 32.74 ms | 2.74 ms |

A per-request extra of about 2.5 ms fits all three. A constant total offset
does not (8.15 s, 6.63 s, 2.74 s). If the model holds, render 960 B should
reach about 30 / 32.5 = 92% of real time, and WSL `output_overflow` should
fall from about 80 frames per 30-second call.

The model is derived from aggregates. It does not prove a fixed driver gap,
its cause, or remote audibility. If a single comparison call does not land
near 90-93%, stop changing sizes and reconsider the transfer method (for
example multiple headers per IOCTL or a system audio endpoint), which would
be a design change requiring confirmation.

## Desk results

- MSVC native worker and C# relay compile: PASS; package not activated.
- Candidate source digest and all package pins: PASS.
- `check.ps1`: PASS. Media self-test 79 checks; 240/320/960 B with completion
  batches 1, 3 and queue depth; closing clips of 1, 180, 240, 480 and 1300
  samples; interruption, stop and partial-completion rejection; Python 7
  tests; synthetic normal, long, remote-end and unconfirmed-stop reception.
- Local artifacts:
  `%LOCALAPPDATA%\Temp\opencode\denwamate-activation-20261201\render-960b-20261202\`.