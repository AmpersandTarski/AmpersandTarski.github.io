#!/usr/bin/env bash
# Build the documentation site from local docs folders and serve it on http://localhost:8081.
#
#   scripts/build-local.sh AMPERSAND_DOCS PROTOTYPE_DOCS RAP_DOCS
#
# Each argument is a docs/ folder, e.g. ~/git/Ampersand/docs.  The build fails when
# Docusaurus finds a broken internal link (onBrokenLinks: 'throw'), exactly as in production.
# Afterwards, check every link of the local build with:
#   scripts/check-links.py --site http://localhost:8081 --source ampersand=AMPERSAND_DOCS ...
set -euo pipefail
[ $# -eq 3 ] || { sed -n 2,9p "$0"; exit 2; }
cd "$(dirname "$0")/.."
rm -rf tmp/ampersand tmp/prototype tmp/rap
mkdir -p tmp
cp -R "$1" tmp/ampersand
cp -R "$2" tmp/prototype
cp -R "$3" tmp/rap
docker build -f Dockerfile.localtest -t ampersand-docs-local .
docker rm -f ampersand-docs-local >/dev/null 2>&1 || true
docker run -d --name ampersand-docs-local -p 8081:80 ampersand-docs-local >/dev/null
echo "Serving on http://localhost:8081"
