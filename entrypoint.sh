#!/bin/sh
set -e
python manage.py migrate --noinput
python manage.py oidc_cleartokens
exec "$@"
