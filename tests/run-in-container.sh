#!/bin/sh
# Lint und Tests in einem frischen Container debian:$SUITE
# (Standard trixie; die CI setzt SUITE je unterstützter Debian-Version).
set -eu
SUITE=${SUITE:-trixie}
cd "$(dirname "$0")/.."
exec podman run --rm -v "$PWD:/src:ro,z" "docker.io/library/debian:$SUITE" sh -euc '
	apt-get update -qq
	DEBIAN_FRONTEND=noninteractive apt-get install -qq -y --no-install-recommends openssl gettext \
		python3-yaml python3-jsonschema python3-pytest pyflakes3 shellcheck systemd >/dev/null
	cp -a /src /build && cd /build
	sh po/build.sh
	pyflakes3 bashclub_install tests
	shellcheck tests/*.sh packages/bashclub-updates/bashclub-updates packages/bashclub-updates/checkmk-local
	sh tests/test-bashclub-updates.sh
	python3 -m pytest -q -p no:cacheprovider tests
'
