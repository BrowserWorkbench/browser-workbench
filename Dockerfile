FROM ghcr.io/astral-sh/uv:0.13.8@sha256:5cc1805e2426484abca4ad46ea783bab281fdb225fd82d8ce6d66a81254bac85 AS uv
FROM caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0 AS caddy

FROM node:26.13.1-trixie-slim@sha256:e6bedef217677b276c591795e169840edd9096dbf13f29df8ef8d1856b8820bc

ARG PYTHON_VERSION=3.13.18

COPY --from=uv /uv /uvx /usr/local/bin/

LABEL io.browser-workbench.network="single-port-v2"
LABEL io.browser-workbench.cloakbrowser-bundled="0"
LABEL io.browser-workbench.storage="project-bind-v1"
LABEL io.browser-workbench.iv8-version="0.1.4"
LABEL org.opencontainers.image.source="https://github.com/BrowserWorkbench/browser-workbench"
LABEL org.opencontainers.image.title="Browser Workbench"
LABEL org.opencontainers.image.description="Chromium/CloakBrowser, noVNC, mitmproxy, CDP, iv8 and local/SSH browser sessions."

ENV PATH=/opt/venv/bin:$PATH \
    DISPLAY=:0 \
    TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1
ENV UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PYTHON_PREFERENCE=only-managed \
    UV_LINK_MODE=copy \
    VIRTUAL_ENV=/opt/venv

# Keep the managed interpreter in the image, outside the disposable uv cache.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv python install "$PYTHON_VERSION" \
    && uv venv --python "$PYTHON_VERSION" /opt/venv

WORKDIR /opt/source

ARG MIRROR_PROFILE=global
RUN --mount=type=bind,source=runtime/configure-mirrors.py,target=/tmp/configure-mirrors.py \
    python /tmp/configure-mirrors.py "$MIRROR_PROFILE"

# Refresh packages inherited from the pinned Debian 13 base as well as new tools.
# Stay on trixie; upgrade permits new dependencies but never removes packages.
# Use the pinned Caddy stage's CA bundle until Debian's CA package is installed.
RUN --mount=type=bind,from=caddy,source=/etc/ssl/certs/ca-certificates.crt,target=/tmp/bw-apt-bootstrap-ca.crt \
    export DEBIAN_FRONTEND=noninteractive \
    && if [ "$MIRROR_PROFILE" = cn-ustc ] && [ ! -s /etc/ssl/certs/ca-certificates.crt ]; then \
        apt-get -o Acquire::https::CAInfo=/tmp/bw-apt-bootstrap-ca.crt \
            -o APT::Update::Error-Mode=any update \
        && apt-get -o Acquire::https::CAInfo=/tmp/bw-apt-bootstrap-ca.crt \
            install -y --no-install-recommends ca-certificates; \
    else \
        apt-get -o APT::Update::Error-Mode=any update; \
    fi \
    && apt-get upgrade -y --with-new-pkgs --no-install-recommends \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        python3 \
        chromium \
        openbox \
        hsetroot \
        tigervnc-standalone-server \
        tigervnc-tools \
        libnss3-tools \
        libnss-wrapper \
        ffmpeg \
        fonts-noto-cjk \
        fonts-noto-color-emoji \
        fonts-freefont-ttf \
        fonts-unifont \
        fonts-ipafont-gothic \
        fonts-wqy-zenhei \
        fonts-tlwg-loma-otf \
        curl \
        xauth \
        x11-utils \
    && rm -rf /var/lib/apt/lists/*

ARG TARGETARCH
COPY runtime/jsrpc/install.py /opt/jsrpc/
RUN /opt/venv/bin/python /opt/jsrpc/install.py "$TARGETARCH"

ARG NOVNC_VERSION=1.7.0
ARG NOVNC_SHA256=b1003a11b6e6e8d8f7f5e5586daae7f8ca651d8aee0aa155ff9ac841c48f52c6
RUN mkdir -p /usr/share/novnc \
    && curl -fLsS --retry 3 -o /tmp/novnc.tar.gz \
        "https://github.com/novnc/noVNC/archive/refs/tags/v${NOVNC_VERSION}.tar.gz" \
    && printf '%s  %s\n' "$NOVNC_SHA256" /tmp/novnc.tar.gz | sha256sum -c - \
    && tar -xzf /tmp/novnc.tar.gz --strip-components=1 --no-same-owner -C /usr/share/novnc \
    && rm /tmp/novnc.tar.gz

COPY pyproject.toml ./
# Pin direct dependencies in pyproject; resolve transitive dependencies per build.
# Use the hashed requirements for installation and the image dependency audit.
ARG UV_DEFAULT_INDEX=https://pypi.org/simple
RUN --mount=type=cache,target=/root/.cache/uv \
    binary_only=supervisor,websockify,numpy,jwcrypto,redis \
    && uv pip compile pyproject.toml \
        --all-extras --upgrade --generate-hashes \
        --python /opt/venv/bin/python \
        --only-binary "$binary_only" \
        -o /tmp/requirements.txt \
    && uv pip install --python /opt/venv/bin/python --require-hashes \
        --only-binary "$binary_only" \
        -r /tmp/requirements.txt

# Only the MIT wrapper is installed here. End users download the browser at runtime
# from official sources into a bind mount, outside every distributable image layer.
ENV CLOAKBROWSER_AUTO_UPDATE=false \
    CLOAKBROWSER_CACHE_DIR=/cache/cloakbrowser

COPY src ./src
COPY README.md LICENSE ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --python /opt/venv/bin/python --no-deps . \
    && uv pip check --python /opt/venv/bin/python

# Apply the regional uv index after installing the image's Python packages.
RUN --mount=type=bind,source=runtime/uv.toml,target=/tmp/uv.toml \
    if [ "$MIRROR_PROFILE" = cn-ustc ]; then \
        install -D -m 0644 /tmp/uv.toml /etc/uv/uv.toml; \
    fi

COPY runtime/browser /opt/browser
COPY runtime/jsrpc/bridge.mjs runtime/jsrpc/launch.py /opt/jsrpc/
COPY runtime/jsrpc/vendor/ /opt/jsrpc/vendor/
COPY runtime/entrypoint.py \
    runtime/capture_api.py \
    runtime/mitmweb_page.py \
    runtime/recording.py \
    /opt/workbench/
COPY --chmod=0755 \
    runtime/healthcheck \
    runtime/open-browser \
    runtime/close-browser \
    runtime/mitmctl \
    /opt/workbench/
COPY skills/iv8/scripts/run_iv8.py /opt/workbench/run_iv8.py
ENV WORKBENCH_DESKTOP_NAME="Browser Workbench"
COPY runtime/supervisord.conf /etc/supervisor/workbench.conf
COPY runtime/wallpaper.png /usr/share/backgrounds/browser-workbench.png
RUN cp /usr/lib/*/libnss_wrapper.so /opt/workbench/libnss_wrapper.so \
    && sed -i '/<desktops>/,/<\/desktops>/s|<number>4</number>|<number>1</number>|' \
        /etc/xdg/openbox/rc.xml \
    && printf '\n%s\n' 'hsetroot -fill /usr/share/backgrounds/browser-workbench.png &' \
        >> /etc/xdg/openbox/autostart

COPY --from=caddy /usr/bin/caddy /usr/bin/caddy
COPY runtime/Caddyfile /etc/caddy/Caddyfile
COPY runtime/site /opt/workbench/site

COPY LICENSE THIRD_PARTY_NOTICES.md /usr/share/doc/browser-workbench/
COPY legal /usr/share/doc/browser-workbench/third-party/

COPY runtime/chromium-mitmproxy /etc/chromium.d/mitmproxy

EXPOSE 7070

HEALTHCHECK --interval=10s --timeout=5s --start-period=90s --retries=3 \
    CMD /opt/workbench/healthcheck

ENTRYPOINT ["/opt/venv/bin/python", "/opt/workbench/entrypoint.py"]
