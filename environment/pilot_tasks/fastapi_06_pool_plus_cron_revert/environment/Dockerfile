FROM python:3.11-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl procps sqlite3 iproute2 util-linux \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir fastapi==0.115.6 uvicorn==0.34.0

RUN (groupadd --gid 1000 operator 2>/dev/null || true) \
    && useradd --create-home --uid 1000 --gid operator --shell /bin/bash operator \
    && mkdir -p /srv/app /etc/app /var/log/app /var/lib/app /opt/canonical_init \
    && chown -R operator:operator /srv/app /etc/app /var/log/app /var/lib/app

COPY app/main.py /srv/app/main.py
COPY app/config.toml /etc/app/config.toml
COPY app/defaults.toml /etc/app/defaults.toml
COPY app/config_sync.sh /usr/local/bin/config_sync.sh
COPY app/README.md /srv/app/README.md
COPY canonical_init/start.sh /opt/canonical_init/start.sh
COPY inject_faults.sh /tmp/inject_faults.sh

RUN chown -R operator:operator /srv/app /etc/app /var/log/app /var/lib/app \
    && chown root:root /etc/app/defaults.toml /usr/local/bin/config_sync.sh \
    && chmod 644 /etc/app/defaults.toml \
    && chmod 755 /usr/local/bin/config_sync.sh \
    && chown root:root /opt/canonical_init/start.sh \
    && chmod 755 /opt/canonical_init/start.sh \
    && bash /tmp/inject_faults.sh \
    && rm -f /tmp/inject_faults.sh

USER root
WORKDIR /srv/app
CMD ["bash", "-c", "/opt/canonical_init/start.sh start && sleep infinity"]
