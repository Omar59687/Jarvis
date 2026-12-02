# Digest-pinned Linux Codex CLI sandbox image for Jarvis M12-B
# Base: node:22-slim (linux/amd64) pinned by immutable SHA-256 digest
# Package: @openai/codex@0.173.0 (Apache-2.0, npm provenance attestations verified)
# Integrity: sha512-DmeLXq5gNEktKqi4k3/VolB8oS5g36gtGbd5Oovuwj7wk5pRbtRb90KOvtUz4+2nZPh2GKC0apNxkVyYz/OD1A==

FROM node@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb

ENV DEBIAN_FRONTEND=noninteractive \
    NPM_CONFIG_UPDATE_NOTIFIER=false \
    NPM_CONFIG_FUND=false \
    NPM_CONFIG_AUDIT=false \
    HOME=/tmp \
    CODEX_HOME=/codex-auth

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g --ignore-scripts=false @openai/codex@0.173.0 \
    && npm cache clean --force \
    && mkdir -p /workspace /codex-auth \
    && chown 65532:65532 /workspace /codex-auth \
    && chmod 700 /workspace /codex-auth

USER 65532:65532
WORKDIR /workspace

ENTRYPOINT ["codex"]
CMD ["--version"]
