# Disposable Linux container for benchmark arms (P2-4). NOT BUILT OR RUN YET.
#
# Every competitor arm is installed and run here, never on a workstation:
# a competitor's install or test suite once changed the maintainer machine's
# `py` default. One container per run; it is thrown away afterwards.
#
#   docker build -f bench/container/Dockerfile \
#       --build-arg CLAUDE_CODE_VERSION=<pinned> --build-arg CODEX_VERSION=<pinned> \
#       -t tokenme-bench:<run_id> .
#   docker run --rm -e ANTHROPIC_API_KEY -e TOKENME_BENCH_ALLOW_SPEND=1 \
#       -v "$PWD/bench/results:/work/bench/results" tokenme-bench:<run_id> \
#       python bench/runner.py --wiring --design <design.json> --agent real
#
# Record the image digest in the prereg (environment.container_image_digest).
# Base images are pinned by tag here; pin them by digest before a
# confirmatory run (OWNER action: the digest is not known offline).
FROM python:3.12-slim-bookworm

ARG CLAUDE_CODE_VERSION=OWNER_PIN_ME
ARG CODEX_VERSION=OWNER_PIN_ME
ARG RUST_TOOLCHAIN=1.86.0

ENV TOKENME_BENCH_IN_CONTAINER=1 \
    VENDOR_ROOT=/opt/vendor \
    TOKENME_BENCH_VENDOR_ROOT=/opt/vendor \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates curl nodejs npm build-essential \
 && rm -rf /var/lib/apt/lists/*

# Rust toolchain only for building the external-binary competitors (rtk,
# squeez) from their pinned commits; their sources are never copied into
# the TokenMe tree.
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \
    | sh -s -- -y --profile minimal --default-toolchain "${RUST_TOOLCHAIN}"
ENV PATH=/root/.cargo/bin:/opt/vendor/bin:$PATH

# Host CLIs at the pinned versions recorded in the prereg.
RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" "@openai/codex@${CODEX_VERSION}"

WORKDIR /work
COPY . /work
RUN mkdir -p /opt/vendor/bin

# Vendor arms: `python bench/arms/install.py execute <arm> --vendor-root /opt/vendor`
# for each competitor arm in the design (refused unless its recipe is verified).
# Per-cell steps such as `rtk init -g` run inside each cell's sandboxed HOME.
CMD ["python", "bench/arms/armlib.py"]
