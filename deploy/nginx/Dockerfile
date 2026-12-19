# The gateway: nginx with the configuration in the image, so that what was scanned is what runs.
FROM nginx:1.31.11-alpine@sha256:25a0ee122bb000ec1286aa01f6dd34c8e01fb1a2c730e723398c513093cdc2c8
# The base image is pinned, so it holds the system packages of the day it was built. Take their security fixes.
RUN apk upgrade --no-cache
COPY gateway.conf /etc/nginx/conf.d/default.conf
