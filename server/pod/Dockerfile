# syntax=docker/dockerfile:1
#
# The whole Inkwell server in one container, for hosts that run a single
# container and cannot run Docker themselves (RunPod pods). Same servers as the
# compose stack in server/stack, supervised by supervisord.
#
# Build context: server/   (needs stack/repos checked out with patches applied), plus the
# repository's tools/ as the named context "tools" (the bot service's code):
#   docker buildx build --platform linux/amd64 --build-context tools=../tools \
#       -f pod/Dockerfile -t inkwell-server .
#
# No secrets are baked in: they are generated on first boot into /data, which
# should be a persistent volume. See pod/README.md.

ARG MINIO_IMAGE=pgsty/minio:RELEASE.2026-08-04T00-00-00Z

# --- Go game servers (cross-compiled; static) --------------------------------
FROM --platform=$BUILDPLATFORM golang:1.22-bookworm AS go
ARG TARGETARCH
ENV CGO_ENABLED=0 GOOS=linux GOARCH=$TARGETARCH GOTOOLCHAIN=auto
WORKDIR /src
COPY stack/repos/friends/go.mod stack/repos/friends/go.sum friends/
COPY stack/repos/splatoon/go.mod stack/repos/splatoon/go.sum splatoon/
RUN --mount=type=cache,target=/go/pkg/mod \
    (cd friends && go mod download) && (cd splatoon && go mod download)
COPY stack/repos/friends friends
COPY stack/repos/splatoon splatoon
COPY pod/patches patches
RUN (cd friends && git apply ../patches/friends-public-secure-port.patch) \
 && (cd splatoon && git apply ../patches/splatoon-public-secure-port.patch)
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    cd friends && go build -o /out/friends -ldflags "-X 'main.serverBuildString=inkwell.friends'" .
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    cd splatoon && go build -o /out/splatoon .

# --- Node servers (glibc, to match the final image) ---------------------------
FROM node:20-bookworm AS account
WORKDIR /app
COPY stack/repos/account/package.json stack/repos/account/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY stack/repos/account/ ./
# Inkwell: invite-only sign-up (off until switched on with admin.mjs)
COPY pod/patches/account-invite-only.patch /tmp/
RUN rm -rf .git && git apply /tmp/account-invite-only.patch
RUN npm run build && npm prune --omit=dev && rm -rf src .git

FROM node:20-bookworm AS boss
WORKDIR /app
COPY stack/repos/BOSS/package.json stack/repos/BOSS/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY stack/repos/BOSS/ ./
RUN npm run build && npm prune --omit=dev && rm -rf src .git

FROM ${MINIO_IMAGE} AS minio

# --- Bot service: its Python packages (netifaces has no wheel, so a compiler is needed) -------
FROM ubuntu:24.04 AS bots
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates python3-venv python3-dev gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
COPY --from=tools bot/requirements.txt /tmp/requirements.txt
RUN python3 -m venv /opt/bots && /opt/bots/bin/pip install --no-cache-dir -r /tmp/requirements.txt

# --- Final image ---------------------------------------------------------------
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl gnupg nginx redis-server postgresql dnsmasq supervisor \
        python3-venv openssl procps tini \
    && curl -fsSL https://pgp.mongodb.com/server-8.0.asc | gpg --dearmor -o /usr/share/keyrings/mongodb-8.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/mongodb-8.gpg] https://repo.mongodb.org/apt/ubuntu noble/mongodb-org/8.0 multiverse" \
        > /etc/apt/sources.list.d/mongodb-org-8.0.list \
    && apt-get update && apt-get install -y --no-install-recommends mongodb-org-server mongodb-mongosh mongodb-database-tools \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /etc/nginx/sites-enabled/default

RUN python3 -m venv /opt/mitm && /opt/mitm/bin/pip install --no-cache-dir "mitmproxy==11.1.3"

COPY --from=node:20-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=minio /usr/bin/minio /usr/local/bin/minio
COPY --from=minio /usr/bin/mcli /usr/local/bin/mc
COPY --from=axllent/mailpit:latest /mailpit /usr/local/bin/mailpit
COPY --from=go /out/ /opt/inkwell/bin/
COPY --from=account /app /opt/inkwell/account
COPY --from=boss /app /opt/inkwell/boss

# Launcher updates (manifest + packs), served over HTTPS by the host's proxy.
COPY updates/dist /opt/inkwell/updates
COPY updates/serve.mjs /opt/inkwell/serve.mjs
# Account-server setup script from the stack (servers collection).
COPY stack/scripts/run-in-container/update-account-servers-database.js /opt/inkwell/scripts/
COPY stack/config/mongoose-connect-options.json /opt/inkwell/boss/mongoose-connect-options.json
# Bot service (tools/bot, tools/pia): code only. Its stage data comes from the game and is
# never in the image; it is read from /data/bots/stages.bin.
COPY --from=bots /opt/bots /opt/bots
COPY --from=tools bot/*.py /opt/inkwell/bots/bot/
COPY --from=tools bot/formats/*.py /opt/inkwell/bots/bot/formats/
COPY --from=tools pia/*.py /opt/inkwell/bots/pia/
COPY pod/rootfs/ /

RUN chmod +x /opt/inkwell/*.sh

# 8080/tcp: game HTTP proxy   6000-6001/udp: friends   6006-6007/udp: Splatoon
# 8790/http: launcher updates   7000-7006/udp: bots
VOLUME /data
ENTRYPOINT ["/usr/bin/tini", "--", "/opt/inkwell/entrypoint.sh"]
