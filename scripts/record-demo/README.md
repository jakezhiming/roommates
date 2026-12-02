# Recording the demo

The GIF at the top of the README and the screenshots in `docs/assets/` come from this folder.
Nothing in them is hand-made: one command records all of them, and anyone can rerun it.

```bash
scripts/record-demo/record.sh               # about 2 minutes: 1 to build the image, 1 to record
scripts/record-demo/record.sh --keep-image  # keep the 1.2 GB image, so the next run skips the build
```

It needs Docker and nothing else on the host. It writes:

| File | What it shows |
|---|---|
| `docs/assets/demo.gif` | Three sessions driving their own windows of one Chrome, and a human taking control of one |
| `docs/assets/lock-closeup.png` | A locked window mid-click: the frame, the pill with the session's step, the orange cursor and ring |
| `docs/assets/human-control.png` | The same window after **Take control**: green pill, the human's pointer on the page |
| `docs/assets/doctor.png` | `roommates doctor --from-checkout` in a fresh home |
| `docs/assets/social-preview.png` | The 1280x640 image for the repository's social preview |

## What happens

`record.sh` builds the image from the `Dockerfile` (Debian with Node 22, Chromium, Xvfb,
xdotool, xterm, ffmpeg, gifsicle and the pinned `@playwright/mcp`), then runs `inside.sh` in a
container with no network, the repo mounted read-only, `--memory 4g --cpus 4`, user `demo`,
`HOME=/home/demo` and hostname `demo`.

`inside.sh` sets up what a real machine would have, with the repo's own tools:

1. a 1600x1000 virtual display (Xvfb, no window manager);
2. three Demo Shops (`examples/demo-app/server.py`, ports 8765-8767), one per session, so their
   carts don't share `localStorage`;
3. Chromium through `browser-up` (a fresh profile under the container's home) and the shared MCP
   through `browser-mcp`;
4. `roommates doctor --from-checkout`, saved for the screenshot;
5. `demo.mjs`, which records.

`demo.mjs` starts three `session.mjs` processes. Each one is what a Claude Code session would be:
its own session id and title, `browser-lock lock` with its own pid as the lease owner, its own MCP
connection over HTTP, `browser_tabs` to select its marker tab, then `browser_navigate`,
`browser_click`, `browser_type`, `browser_select_option`, `browser_hover` and `browser_wait_for`,
narrating each step with `browser-lock say`. Their windows are tiled with CDP
`Browser.setWindowBounds`; the fourth tile is an xterm running `leases.sh`, which reprints
`browser-lock leases` twice a second.

While the sessions run, the "human" is real X input from `xdotool`: a click into the locked
reports window (blocked, the pill turns yellow), **Take control** (green), three wheel notches,
**Hand back**. Each click waits for a moment when no agent action is running in that page:
during an action the shield is down (that's how the agent's own input lands), so a click then
would go through, which is the gap `docs/modules/browser.md` describes. The reports session waits
while the window is the human's, then carries on. ffmpeg
records the display (x11grab, 15 fps, lossless), and the GIF is made with
`palettegen`/`paletteuse` at 15 fps and 1200 px wide, then `gifsicle -O3 --lossy` until it is
under 5 MB.

The stills come after the recording, with the checkout window alone at 1280x800: a burst of
frames around one click, of which `assets.py pick-frame` keeps the one with the most of the
overlay's orange (the cursor and ring at their largest), then a real **Take control** and a
wheel notch for the green state. `doctor.png` and `social-preview.png` are HTML pages
(`assets.py`) rendered by the same Chromium, headless.

## Keeping it clean

Pictures can't be grepped, so the recording only ever shows things made here: the Demo Shop on
`127.0.0.1`, invented names and addresses, the test card, generic session titles
("demo: checkout flow"), a fresh Chromium profile, a home folder and hostname named `demo`, and
`$ ` as the prompt. The container has no network, so no real site can load. After a rerun, look
at the frames before you commit them:

```bash
mkdir -p /tmp/frames && ffmpeg -loglevel error -i docs/assets/demo.gif -vf "select='not(mod(n\,30))'" -vsync vfr /tmp/frames/%02d.png
```

## When it breaks

- **The GIF is over 5 MB** after `--lossy=120`: shorten the plans in `session.mjs`, or lower the
  frame rate or width in `inside.sh`.
- **A session's step fails** (`demo: demo: cart: cart failed: ...`): the Demo Shop's selectors
  changed. `session.mjs` uses the stable ones listed in `examples/demo-app/README.md`.
- **The human's clicks miss the pill**: `toScreen()` in `demo.mjs` maps viewport points to the
  screen from `window.screenX/screenY` and the outer and inner sizes, which assumes Chromium draws
  its own frame (no window manager).
- **Chromium shows its own prompts** (sign-in, save card): the `Dockerfile` turns them off with a
  managed policy in `/etc/chromium/policies/managed/`; a new prompt needs a new policy there.
- **To look at the raw recording**: run `inside.sh` yourself with `-e DEMO_KEEP_WORK=1` added to
  the `docker run` line in `record.sh`; it copies `demo.mkv`, `timeline.json` and the rest into
  the output folder's `work/`.
- The image's Chromium comes from Debian's archive, so its version moves with the base image.
- The container's kernel is the host's, so `roommates doctor` reports the host's platform and
  memory (on a WSL2 host it says `wsl`), and `inside.sh` sets `wsl_use_linux_chrome = true` so
  `browser-up` starts the container's Chromium either way.
