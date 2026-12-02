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

## Authorized real comparison (one 111 callback)

User approval: "反映して1回確認". Candidate `c85f78d` was deployed after
backing up `fed5061` (WSL `/home/user/_temp/DenwaMate/render-960b-20261202-before`,
local `render-960b-20261202/windows-before`). Call run:
`run-7eb75ea57224a25e0bd6df25d565477a`.

| Measurement | 240 B | 320 B | 960 B |
| --- | ---: | ---: | ---: |
| Completed render requests | 3205 | 2605 | 937 |
| PCM-equivalent / streaming interval | 74.68% | 79.71% | 85.72% |
| Mean interval / request | 10.04 ms | 12.54 ms | 35.00 ms |
| Interval minus request PCM | 2.54 ms | 2.54 ms | 5.00 ms |
| Capture samples / streaming interval | 91.8% | 91.6% | 92.2% |
| WSL `output_overflow` frames | 81 | 82 | 79 |

Result: the prediction (about 92%) was NOT met. The fixed ~2.5 ms
per-request model does not hold at 960 B, so it is rejected. The ratio rose
monotonically with request size, but per the plan, size changes stop here.
WSL output overflow stayed near 80 frames in all three runs, so the dropped
AI-output frames are not explained by the render completion ratio.

Reception: history 21st record `25aaff0f-ab25-4e64-adf5-90f0a58666d9`
`channel-ended/ended`, no first media error; STT rows caller 56 and
assistant 17; usage `820b0b2f2fd625158b80666057dc0f09` finished/closed,
one Live connection, 31 s; worker exit 20, cleanup confirmed. The following
standby `run-3bb451faf722baa255ccfc27a00af2ce` was already stopped (exit 0,
cleanup confirmed) when checked. Runtime remains this candidate, standby off;
`main` remains `09bb1b4`; no further calls.