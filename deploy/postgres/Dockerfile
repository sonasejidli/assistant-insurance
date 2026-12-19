# Makes copies of the database and loads them again. It starts from the image of the database itself, so that the
# programs that write and read a copy are never older than the server.
FROM postgres:18-alpine@sha256:5a7b763f3942d5a6fb42d1d966db8b86de69dfb6ebe7a95670231bc110622a9d
# The base image is pinned, so it holds the system packages of the day it was built. Take their security fixes.
# gnupg encrypts the copies. The program that changes users is removed: nothing here runs as root.
RUN apk upgrade --no-cache \
    && apk add --no-cache gnupg \
    && rm /usr/local/bin/gosu \
    && install -d -o postgres -g postgres -m 0700 /backups
COPY --chmod=0755 backup.sh /usr/local/bin/backup.sh
USER postgres
ENTRYPOINT ["backup.sh"]
CMD ["every"]
