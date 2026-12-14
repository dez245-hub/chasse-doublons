#!/usr/bin/env bash
# Copyright (C) 2026 DEZ245
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Désinstalle Purgatör v1.5 (et les restes de l'ancien nom Chasse-Doublons).
# N'enlève QUE ce que l'installeur a mis : l'app, son venv, l'icône, le raccourci.
# Aucun de tes fichiers personnels n'est touché.
#
set -e
for slug in purgator chasse-doublons; do
    rm -f -- "$HOME/Applications/$slug.py"
    rm -f -- "$HOME/.local/share/applications/$slug.desktop"
    rm -f -- "$HOME/.local/share/$slug/$slug.png"
    if [ -d "$HOME/.local/share/$slug/venv" ]; then
        rm -rf -- "$HOME/.local/share/$slug/venv"
    fi
    rmdir -- "$HOME/.local/share/$slug" 2>/dev/null || true
done
update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
echo "Purgatör désinstallé. Tes fichiers, eux, sont intacts."
