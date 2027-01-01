# Native TV UI review

**Verdict: SHIP the reviewed native UI.** The familiar full-width hero and large channel tiles match the requested TVBox-style browsing flow. The reviewed renders have clear focus, readable Vietnamese text, useful empty states, and no clipped primary controls or channel text in the checked cases.

## Evidence

`TvScreenshotTest` rendered the real `MainActivity` on Windows using Robolectric 4.16.1, native graphics, and Android SDK 28. The latest reviewed result reports **6 tests, 0 failures, 0 errors** (`2027-01-01T08:12:09Z`).

| Capture in `.impeccable/review/` | Checked state |
| --- | --- |
| `tv-1080.png` | Home grid, 1920 × 1080 |
| `tv-720.png` | Home grid, 1280 × 720 |
| `tv-1080-font130.png` | Home grid, 130% text size |
| `tv-empty.png` | Empty search with usable search focus and disabled Watch action |
| `tv-watch.png` | Viewing layout without playback |
| `tv-watch-font130.png` | Viewing layout, 130% text size |

Assertions cover channel focus, minimum row target height, visible control bounds including ancestor clipping, channel/title/count text height, Options tray controls, and absence of player creation. Visual review checked hierarchy, contrast, spacing, and the corrected large-text clipping.

## Scope and limits

The screenshot fixture is a local, logo-free synthetic catalog. It prevents catalog refresh, logo downloads, and media playback. These PNGs are review renders; they are not pixel-diff regression baselines.

This verdict covers the reviewed native UI and its local fixture checks. It does not establish physical remote behavior, hardware video decoding, live-provider availability, or RAM/frame-time performance on a TV box. Those require a device run. Any later production change remains subject to the final build and integration checks.
