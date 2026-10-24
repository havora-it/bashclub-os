#!/bin/sh
# Texte des Installers nach po/bashclub-install.pot ziehen und in alle
# po/<sprache>.po einpflegen (xgettext, msgmerge aus dem Paket gettext).
set -eu
cd "$(dirname "$0")/.."
xgettext --language=Python --keyword=_ --from-code=UTF-8 --add-comments=Übersetzer \
	--package-name=bashclub-install --msgid-bugs-address=thorsten@bashclub.org \
	-o po/bashclub-install.pot bashclub_install/*.py
sed -i 's/charset=CHARSET/charset=UTF-8/' po/bashclub-install.pot
for po in po/*.po; do
	msgmerge --quiet --update --backup=none "$po" po/bashclub-install.pot
done
