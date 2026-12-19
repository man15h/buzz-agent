# Headless Buzz agent: buzz-acp + buzz CLI (built from source) + Claude Code,
# plus Grok Build and Gemini CLI for agents that run on xAI or Google. Works
# in its own checkout under /workspace.
ARG BUZZ_REF=desktop-v0.5.28

# Rust 1.95 to match Buzz's rust-toolchain.toml (channel = "1.95.0" at
# desktop-v0.5.28; upstream renamed its tags from v0.5.x to desktop-v0.5.x
# after v0.5.2).
FROM rust:1.95-bookworm AS builder
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential git pkg-config libssl-dev ca-certificates \
    && rm -rf /var/lib/apt/lists/*
ARG BUZZ_REF
WORKDIR /build
RUN git clone --depth 1 --branch "${BUZZ_REF}" https://github.com/block/buzz .
# buzz-acp asks for ACP protocol v2 but only speaks v1: a v2 `session/prompt`
# reply has no `stopReason`, which it rejects on every turn. Adapters up to
# claude-agent-acp 0.94.0 negotiated down to v1 anyway; 0.95.0+ answer v2.
# Upstream deleted buzz-acp from main, so there is no fix to follow; the patch
# asks for v1, which is what agents here have always run. It is shared by every
# runtime: Grok Build 1.0.70 answers v1 to both versions, so a Grok agent
# loses nothing. Another adapter that used to answer v2 would now get its
# standing instructions in the first prompt instead of in session/new.
COPY patches/ /patches/
RUN git apply /patches/*.patch
# buzz-acp = the agent harness; buzz (buzz-cli) = client CLI used at startup to
# self-join open channels / open a DM to the owner (bootstrap in entrypoint.sh).
RUN cargo build --release --locked -p buzz-acp -p buzz-cli --bin buzz-acp --bin buzz \
    && strip target/release/buzz-acp target/release/buzz

FROM node:24.22.2-bookworm-slim
# Runtime toolset so agents can do real work: shell tooling, python, build
# tools, ssh git remotes, plus the Chromium/Playwright runtime libs + fonts and
# bubblewrap (Claude Code sandbox). Everything here has a caller in
# entrypoint.sh, buzz-acp, the Claude Code binary, Grok Build or Gemini CLI,
# or is agent-shell tooling kept on purpose; wget, zip and rsync had neither
# and were dropped.
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates libssl3 git tini gosu \
      curl jq ripgrep less procps unzip openssh-client \
      build-essential python3 python3-pip python3-venv \
      tmux bubblewrap \
      libglib2.0-0 libnspr4 libnss3 libatk1.0-0 libatk-bridge2.0-0 libdbus-1-3 \
      libcups2 libxkbcommon0 libatspi2.0-0 libxcomposite1 libxdamage1 libxfixes3 \
      libxrandr2 libgbm1 libcairo2 libpango-1.0-0 libasound2 \
      fonts-liberation fonts-noto-color-emoji \
      && rm -rf /var/lib/apt/lists/*
# Claude Code + its ACP adapter (what buzz-acp drives over stdio).
#
# The adapter is PINNED and Claude Code is not, deliberately. The adapter
# decides which BUZZ_ACP_MODEL strings are accepted — an unrecognised one
# doesn't fail, it silently falls back to a smaller context — so letting it
# float means agent model behaviour can change on a rebuild with nothing in
# the diff to explain it. Bump ACP_VERSION on purpose, and check
# `claude-agent-acp` still accepts your default model afterwards.
# Claude Code floats because we want current.
# 0.95.0+ reject buzz-acp's v2 initialize (-32602, `info` vs `clientInfo`) and
# would break every turn if it passed; patches/ makes buzz-acp ask for v1
# instead. Before a bump, run scripts/acp-replay.py (initialize, session/new,
# one prompt) against the candidate.
ARG ACP_VERSION=0.117.1
# npm's download cache (/root/.npm/_cacache) is read by nothing after the
# build, so each npm install cleans it in its own RUN: a later RUN would not
# shrink the layer.
RUN npm install -g "@agentclientprotocol/claude-agent-acp@${ACP_VERSION}" @anthropic-ai/claude-code \
    && npm cache clean --force
# Two Claude Code binaries ship, so the build log records both: the floating
# global CLI, and the adapter's bundled SDK binary — the one buzz-acp actually
# executes (pinned transitively by ACP_VERSION). The second line is the version
# agents really run; the path is amd64-only, like the build.
RUN claude --version \
    && "$(npm root -g)/@agentclientprotocol/claude-agent-acp/node_modules/@anthropic-ai/claude-agent-sdk-linux-x64/claude" --version
# Grok Build: xAI's coding agent, which speaks ACP natively over stdio
# (`grok agent stdio`), so buzz-acp drives it the same way it drives the
# Claude adapter — an agent picks it with BUZZ_ACP_AGENT_COMMAND=grok, and
# nothing changes for agents that don't. Fetched as the static binary the
# official installer (x.ai/cli/install.sh) would fetch, without the installer:
# it verifies no checksum and defaults to "latest", and this image pins both.
# The version is one xAI publishes on https://x.ai/cli/stable; the checksum
# was taken from that download. Bump the two together.
#
# Auto-update is the agent's job to refuse, not the image's to hide: the
# binary self-updates into $HOME/.grok/bin unless told not to, so a Grok
# agent's BUZZ_ACP_AGENT_ARGS must carry --no-auto-update (README).
ARG GROK_VERSION=1.0.70
ARG GROK_SHA256=22d281c5964c5444147328096ba2a221f3f0874c6858e27c825656a80f6e58e9
RUN curl -fsSL --connect-timeout 10 -o /usr/local/bin/grok \
      "https://x.ai/cli/grok-${GROK_VERSION}-linux-x86_64" \
    && echo "${GROK_SHA256}  /usr/local/bin/grok" | sha256sum -c - \
    && chmod 0755 /usr/local/bin/grok \
    && grok --version
# Gemini CLI: Google's coding agent, which also speaks ACP natively over stdio
# (`gemini --acp`) — an agent picks it with BUZZ_ACP_AGENT_COMMAND=gemini.
# Installed from the npm tarball rather than by package name so the checksum
# can be checked before npm sees it; the tarball is a self-contained bundle
# whose only dependencies are optional, exact-pinned natives (node-pty,
# keytar). The checksum was taken from the registry download. Bump the two
# together. Auto-update runs only in the interactive UI, never under --acp.
ARG GEMINI_VERSION=0.74.1
ARG GEMINI_SHA256=12d15ca4ec5e94022ef7a82ea18328beb3c785d3cdb5fc1c42504f84bf2ae412
RUN curl -fsSL --connect-timeout 10 -o /tmp/gemini-cli.tgz \
      "https://registry.npmjs.org/@google/gemini-cli/-/gemini-cli-${GEMINI_VERSION}.tgz" \
    && echo "${GEMINI_SHA256}  /tmp/gemini-cli.tgz" | sha256sum -c - \
    && npm install -g /tmp/gemini-cli.tgz \
    && npm cache clean --force \
    && rm /tmp/gemini-cli.tgz \
    && gemini --version
COPY --from=builder /build/target/release/buzz-acp /usr/local/bin/buzz-acp
COPY --from=builder /build/target/release/buzz /usr/local/bin/buzz
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh
ENV BUZZ_ACP_AGENT_COMMAND=claude-agent-acp
ENTRYPOINT ["tini", "--", "/usr/local/bin/entrypoint.sh"]
