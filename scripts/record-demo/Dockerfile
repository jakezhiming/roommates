# The box the demo GIF and screenshots are recorded in: a virtual X display, Chromium, the
# pinned @playwright/mcp, ffmpeg and xdotool. Nothing from the host goes in: record.sh mounts the
# repo read-only and an output folder, and runs the container without a network.
FROM node:22-bookworm-slim

ARG MCP_VERSION=0.0.86
ARG UID=1000
ARG GID=1000

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    TZ=UTC \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      chromium xvfb xdotool xterm x11-utils ffmpeg gifsicle python3 procps git libnotify-bin xclip \
      fonts-dejavu-core fonts-liberation2 fonts-inter \
 && rm -rf /var/lib/apt/lists/*

# Keep Chromium's own prompts out of the recording: the "Sign in to Chromium?" button and the
# offer to save the test card the checkout session types.
RUN mkdir -p /etc/chromium/policies/managed \
 && printf '%s\n' '{"BrowserSignin": 0, "AutofillCreditCardEnabled": false, "AutofillAddressEnabled": false, "PasswordManagerEnabled": false}' \
      >/etc/chromium/policies/managed/record-demo.json

# The image's own node user takes uid 1000; give it up so `demo` can match the host's uid, and
# the files written to the output folder belong to whoever ran record.sh.
RUN userdel -r node 2>/dev/null || true \
 && (getent group "$GID" >/dev/null || groupadd -g "$GID" demo) \
 && useradd -m -u "$UID" -g "$GID" -s /bin/bash demo

# The MCP every "session" shares, installed once at build time (browser-mcp --no-install uses it).
RUN npm install --prefix /opt/playwright-mcp --no-audit --no-fund --save-exact "@playwright/mcp@${MCP_VERSION}" \
 && chown -R "$UID:$GID" /opt/playwright-mcp

USER demo
ENV HOME=/home/demo
WORKDIR /home/demo
