# Custom Keycloak image: phasetwo keycloak-events provider baked in via kc.sh build.
#
# Official KC pattern: copy provider JAR into the KC base image and run kc.sh build
# in the SAME stage — no separate final stage and no COPY --from=builder /opt/keycloak/.
# The three-stage approach (builder → COPY → final) silently drops the Quarkus SPI
# index for EventListenerProviderFactory in KC 26.x overlay FS; single-final-stage
# avoids this by keeping all writes in one layer context.
#
# Version pins: KC 26.7.0 + keycloak-events 0.57（版本未變，2026-08-21 因 gitlab.com
# 遷移正式環境 registry 切換強制重建同版本 image——base image／JAR 皆為 digest／SHA256
# 釘死，重建內容與先前自架站產出的版本一致，非版本升級，不需走下方 checklist）。
# Upgrade checklist:
#   1. Bump ARG JAR_URL / JAR_SHA256 (Stage 1)
#   2. Bump KC image tag + digest in Stage 2 FROM line
#   3. Update IMAGE_TAGS_OVERRIDE in build-kc CI job
#   4. After CI push: pin new @sha256 in statefulset.yaml

# ── Stage 1: download + SHA256-verify JAR (no Maven Central at runtime) ────────
FROM alpine:3.24@sha256:be2656061b536c1883c4034790e21d0a09c5aaaf51968b89368a3c0371ea2c9a AS downloader

ARG JAR_URL="https://repo1.maven.org/maven2/io/phasetwo/keycloak/keycloak-events/0.57/keycloak-events-0.57.jar"
ARG JAR_SHA256="7297980df76e4af3ce890f88041cf66543a2f2d9626023f55cf3f0a39d0c9d10"

RUN apk add --no-cache curl && \
    curl -sSfL --retry 3 --retry-delay 5 "${JAR_URL}" -o /keycloak-events.jar && \
    echo "${JAR_SHA256}  /keycloak-events.jar" | sha256sum -c -

# ── Stage 2 (final): KC + JAR baked in ─────────────────────────────────────────
# COPY provider into providers/ then run kc.sh build in the same image layer.
# Build flags must match the runtime start --optimized flags.
FROM quay.io/keycloak/keycloak:26.7.0@sha256:2eb3cd316835c990e69e26ade292ffa78f6fb0db7d5fc6377463c162e1979ac0

COPY --from=downloader /keycloak-events.jar /opt/keycloak/providers/keycloak-events-0.57.jar

RUN /opt/keycloak/bin/kc.sh build \
    --db=postgres \
    --http-enabled=true \
    --health-enabled=true \
    --metrics-enabled=true \
    --cache=local
