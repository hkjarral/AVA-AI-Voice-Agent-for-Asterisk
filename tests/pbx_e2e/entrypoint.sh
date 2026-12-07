#!/bin/sh
set -eu
case "${FIXTURE_INCLUDES:-yes}" in
    yes) ;;
    no) sed -i '/^#include /d' /etc/asterisk/extensions.conf /etc/asterisk/ari.conf /etc/asterisk/http.conf ;;
    *) exit 2 ;;
esac
exec asterisk -f -C /etc/asterisk/asterisk.conf
