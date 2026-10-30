#!/bin/sh
# Lint und Tests in einem frischen Container debian:$SUITE
# (Standard trixie; die CI setzt SUITE je unterstützter Debian-Version).
set -eu
SUITE=${SUITE:-trixie}
cd "$(dirname "$0")/.."
exec podman run --rm -v "$PWD:/src:ro,z" "docker.io/library/debian:$SUITE" sh -euc '
	apt-get update -qq
	DEBIAN_FRONTEND=noninteractive apt-get install -qq -y --no-install-recommends openssl gettext \
		python3-yaml python3-jsonschema python3-pytest pyflakes3 shellcheck gitleaks systemd >/dev/null
	cp -a /src /build && cd /build
	sh po/build.sh
	sh tests/lint.sh
	sh tests/test-bashclub-updates.sh
	sh tests/test-bashclub-updates-checkmk.sh
	sh tests/test-bashclub-be.sh
	sh tests/test-bashclub-be-factory.sh
	python3 -m pytest -q -p no:cacheprovider tests
'
