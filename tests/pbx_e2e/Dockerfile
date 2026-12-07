FROM debian:bookworm-slim AS build
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends build-essential bzip2 ca-certificates curl libedit-dev libjansson-dev libsqlite3-dev libssl-dev libxml2-dev libncurses-dev libcurl4-openssl-dev liburiparser-dev uuid-dev pkg-config && rm -rf /var/lib/apt/lists/*
WORKDIR /source
RUN curl -fsSL --retry 2 https://downloads.asterisk.org/pub/telephony/asterisk/old-releases/asterisk-20.20.1.tar.gz -o release.tgz && echo '32ef7db8e449629128eb5f7e42d3d704f03daacb91d76ee694a9acf7f1fd53e2  release.tgz' | sha256sum -c - && tar -xzf release.tgz --strip-components=1
RUN ./configure --libdir=/usr/lib --without-pjproject --without-dahdi --without-pri --without-oss --without-gsm && make menuselect.makeopts && menuselect/menuselect --disable BUILD_NATIVE --disable-category MENUSELECT_CORE_SOUNDS --disable-category MENUSELECT_MOH --disable-category MENUSELECT_EXTRA_SOUNDS menuselect.makeopts && make -j4 && make DESTDIR=/fixture install && rm -rf /fixture/var/run
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends libjansson4 libedit2 libsqlite3-0 libssl3 libxml2 libncurses6 libcurl4 liburiparser1 libuuid1 python3-websocket && rm -rf /var/lib/apt/lists/*
COPY --from=build /fixture/ /
COPY conf/ /etc/asterisk/
COPY entrypoint.sh /usr/local/bin/fixture-entrypoint
RUN mkdir -p /var/run/asterisk /var/spool/asterisk /var/lib/asterisk /var/log/asterisk /var/cache/asterisk && chown -R 999:996 /etc/asterisk /var/run/asterisk /var/log/asterisk /var/lib/asterisk /var/spool/asterisk /var/cache/asterisk && chmod 0775 /etc/asterisk && chmod 0664 /etc/asterisk/*_custom.conf && chmod 0755 /usr/local/bin/fixture-entrypoint
USER 999:996
ENTRYPOINT ["/usr/local/bin/fixture-entrypoint"]
