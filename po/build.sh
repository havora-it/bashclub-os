#!/bin/sh
# po/<sprache>.po → bashclub_install/locale/<sprache>/LC_MESSAGES/bashclub-install.mo
set -eu
cd "$(dirname "$0")/.."
for po in po/*.po; do
	language=$(basename "$po" .po)
	mkdir -p "bashclub_install/locale/$language/LC_MESSAGES"
	msgfmt --check -o "bashclub_install/locale/$language/LC_MESSAGES/bashclub-install.mo" "$po"
done
