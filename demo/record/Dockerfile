# The clean room the demo is recorded in: no host paths, no user settings, a fresh
# Claude Code configuration. record.sh builds it, from the repo root.
FROM debian:trixie-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git python3 \
 && rm -rf /var/lib/apt/lists/*
RUN useradd -m -s /bin/bash dev && mkdir -p /work /src/echtpy /out && chown -R dev:dev /work /src /out
USER dev
ENV HOME=/home/dev
ENV PATH=/home/dev/.local/share/mise/shims:/home/dev/.local/bin:/usr/local/bin:/usr/bin:/bin

# The pinned tools (uv, the Relate command line, the DuckDB command line), for every directory.
RUN curl -fsSL https://mise.run | sh
COPY --chown=dev:dev mise.toml /home/dev/.config/mise/config.toml
RUN mise install

# Claude Code, from its own installer.
RUN curl -fsSL https://claude.ai/install.sh | bash

# echtpy, from this checkout.
COPY --chown=dev:dev pyproject.toml uv.lock .python-version LICENSE /src/echtpy/
COPY --chown=dev:dev src /src/echtpy/src
RUN uv tool install /src/echtpy

ENV CLAUDE_CONFIG_DIR=/home/dev/claude-config
WORKDIR /work
