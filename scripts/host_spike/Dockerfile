# Disposable Linux container for the P1-1 host spike (never published).
# Pins Claude Code to the version the fixtures name; bump both together.
#   docker build -t tokenme-spike scripts/host_spike
#   docker run --rm -e ANTHROPIC_API_KEY -e TOKENME_SPIKE_ALLOW_SPEND=1 \
#     -v "$PWD:/work" tokenme-spike \
#     python3 scripts/host_spike/run_spike.py --live --out /work/spike-out
# Every --live probe is a paid session. Not run on the development machine.
FROM node:20.18.1-bookworm-slim
ARG CLAUDE_CODE_VERSION=2.1.123
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 git ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}"
RUN useradd -m spike
USER spike
WORKDIR /work
