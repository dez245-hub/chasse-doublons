#!/usr/bin/env bash
#
# Désinstalle Chasse-Doublons v1.1.
# N'enlève QUE ce que l'installeur a mis : l'app, son venv, le raccourci.
# Aucun de tes fichiers personnels n'est touché.
#
set -e
rm -f "$HOME/Applications/chasse-doublons.py"
rm -f "$HOME/.local/share/applications/chasse-doublons.desktop"
if [ -d "$HOME/.local/share/chasse-doublons/venv" ]; then
    rm -rf -- "$HOME/.local/share/chasse-doublons/venv"
fi
rmdir "$HOME/.local/share/chasse-doublons" 2>/dev/null || true
update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
echo "Chasse-Doublons désinstallé. Tes fichiers, eux, sont intacts."
