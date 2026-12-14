#!/usr/bin/env bash
# Copyright (C) 2026 DEZ245
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Installeur de Purgatör v1.5 (anciennement Chasse-Doublons)
# Roule-le depuis le dossier décompressé :  bash installer.sh
#   Option : bash installer.sh --sans-bonus   (pas de librairies photo/audio)
#
# - App        : ~/Applications/purgator.py
# - Environnement Python (venv, voit le GTK d'apt) : ~/.local/share/purgator/venv
# - Raccourci  : ~/.local/share/applications/purgator.desktop
# - Icône      : ~/.local/share/purgator/purgator.png (emblème Athanor)
#
# Si l'ancienne version « Chasse-Doublons » est installée, l'installeur enlève
# SEULEMENT ce que l'ancien installeur avait posé (app, raccourci, icône, venv).
#
set -e

ICI="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$HOME/Applications"
DATA_DIR="$HOME/.local/share/purgator"
VENV="$DATA_DIR/venv"
DESKTOP_DIR="$HOME/.local/share/applications"
BONUS=1
[ "${1:-}" = "--sans-bonus" ] && BONUS=0

echo "→ Installation de Purgatör v1.5…"

# 1. GTK (apt) — obligatoire
if python3 -c "import gi; gi.require_version('Gtk','3.0'); from gi.repository import Gtk" >/dev/null 2>&1; then
    echo "  ✓ GTK3 / PyGObject présents."
else
    echo "  ✗ GTK3 / PyGObject manquants. Installe-les pis relance :"
    echo "      sudo apt install python3-gi gir1.2-gtk-3.0"
    exit 1
fi

# 2. Ancienne installation (nom « Chasse-Doublons », ≤ 1.4)
#    Uniquement les fichiers que l'ancien installeur posait. Rien de perso.
ANCIEN_DATA="$HOME/.local/share/chasse-doublons"
ANCIENS=(
    "$APP_DIR/chasse-doublons.py"
    "$DESKTOP_DIR/chasse-doublons.desktop"
    "$ANCIEN_DATA/chasse-doublons.png"
)
trouve=0
for f in "${ANCIENS[@]}"; do
    if [ -f "$f" ]; then rm -f -- "$f"; echo "  ✓ Ancien fichier enlevé : $f"; trouve=1; fi
done
if [ -d "$ANCIEN_DATA/venv" ]; then
    rm -rf -- "$ANCIEN_DATA/venv"; echo "  ✓ Ancien venv enlevé : $ANCIEN_DATA/venv"; trouve=1
fi
rmdir -- "$ANCIEN_DATA" 2>/dev/null || true
[ "$trouve" = "1" ] && echo "  ℹ Chasse-Doublons remplacé par Purgatör."

# 3. Copie de l'app
mkdir -p "$APP_DIR" "$DESKTOP_DIR" "$DATA_DIR"
cp "$ICI/purgator.py" "$APP_DIR/"
chmod +x "$APP_DIR/purgator.py"
echo "  ✓ App copiée dans : $APP_DIR/purgator.py"
ICONE="edit-find"
if [ -f "$ICI/purgator.png" ]; then
    cp "$ICI/purgator.png" "$DATA_DIR/purgator.png"
    ICONE="$DATA_DIR/purgator.png"
fi

# 4. venv (--system-site-packages pour voir le GTK d'apt ; pip --user est bloqué par PEP 668)
PY="python3"
if [ ! -x "$VENV/bin/python3" ]; then
    if python3 -m venv --system-site-packages "$VENV" >/dev/null 2>&1; then
        echo "  ✓ Environnement Python créé : $VENV"
    else
        echo "  ⚠ Impossible de créer le venv. Installe le module venv :"
        echo "      sudo apt install python3-venv"
        echo "    (L'app marche quand même en mode « Doublons exacts » + utilitaires.)"
        BONUS=0
    fi
fi
[ -x "$VENV/bin/python3" ] && PY="$VENV/bin/python3"

# 5. Modes bonus : Pillow/imagehash/numpy (photos), mutagen (audio)
if [ "$BONUS" = "1" ] && [ "$PY" != "python3" ]; then
    echo "  … installation des modes bonus (pillow imagehash numpy mutagen)"
    if "$PY" -m pip install --quiet --upgrade pillow imagehash numpy mutagen; then
        echo "  ✓ Modes bonus prêts (photos similaires/floues, audio)."
    else
        echo "  ⚠ L'installation des modes bonus a échoué (réseau ?). Relance plus tard."
        echo "    « Doublons exacts » et les utilitaires marchent sans ça."
    fi
elif [ "$BONUS" = "0" ]; then
    echo "  ℹ Modes bonus sautés. Relance « bash installer.sh » pour les ajouter."
fi

# 6. Raccourci de menu
cat > "$DESKTOP_DIR/purgator.desktop" << DESK
[Desktop Entry]
Type=Application
Name=Purgatör
GenericName=Trouveur de doublons
Comment=Trouveur de fichiers en double (anciennement Chasse-Doublons)
Keywords=doublons;duplicates;chasse-doublons;purgator;
Exec="$PY" "$APP_DIR/purgator.py"
Icon=$ICONE
Categories=Utility;
Terminal=false
StartupWMClass=purgator.py
DESK
update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
echo "  ✓ Raccourci de menu créé."

echo ""
echo "Fini ! Cherche « Purgatör » dans ton menu,"
echo "ou lance-le avec :  \"$PY\" \"$APP_DIR/purgator.py\""
