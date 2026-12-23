FROM nginx:1.27-alpine

RUN apk add --no-cache bash python3 curl procps

RUN addgroup -g 1000 -S operator \
    && adduser -u 1000 -S -D -H -G operator -s /bin/sh operator \
    && mkdir -p /srv/app /etc/app /var/log/app /var/lib/app /opt/canonical_init \
    && mkdir -p /var/lib/nginx/client_body /var/lib/nginx/proxy /var/lib/nginx/fastcgi \
       /var/lib/nginx/uwsgi /var/lib/nginx/scgi /var/log/nginx \
    && rm -f /etc/nginx/conf.d/default.conf /var/log/nginx/access.log /var/log/nginx/error.log \
    && : >/var/log/nginx/access.log \
    && : >/var/log/nginx/error.log \
    && chown -R operator:operator /srv/app /etc/app /var/log/app /var/lib/app \
       /var/lib/nginx /var/log/nginx /etc/nginx/conf.d

COPY app/inventory_api.py /srv/app/inventory_api.py
COPY app/items.json /var/lib/app/items.json
COPY app/static/ /srv/static/
COPY app/assets/ /srv/assets/
COPY app/nginx.conf /etc/nginx/nginx.conf
COPY app/app.conf /etc/nginx/conf.d/app.conf
COPY app/README.md /srv/app/README.md
COPY canonical_init/start.sh /opt/canonical_init/start.sh
COPY inject_faults.sh /tmp/inject_faults.sh

RUN chown -R operator:operator /srv/app /etc/app /var/log/app /var/lib/app \
       /var/lib/nginx /var/log/nginx /etc/nginx/conf.d /srv/static /srv/assets \
    && chown operator:operator /var/lib/app/items.json \
    && chown root:root /opt/canonical_init/start.sh \
    && chmod 755 /opt/canonical_init/start.sh \
    && bash /tmp/inject_faults.sh \
    && rm -f /tmp/inject_faults.sh

USER operator
WORKDIR /srv/app
# Clear the base image entrypoint so `docker run <image> <cmd>` stays overridable,
# then boot the stack and keep the container alive.
ENTRYPOINT []
CMD ["bash", "-c", "/opt/canonical_init/start.sh start && sleep infinity"]
