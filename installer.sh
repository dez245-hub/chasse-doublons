#!/usr/bin/env bash
#
# Installeur de Chasse-Doublons v1.1
# Roule-le depuis le dossier décompressé :  bash installer.sh
#   Option : bash installer.sh --sans-bonus   (pas de librairies photo/audio)
#
# - App        : ~/Applications/chasse-doublons.py
# - Environnement Python (venv, voit le GTK d'apt) : ~/.local/share/chasse-doublons/venv
# - Raccourci  : ~/.local/share/applications/chasse-doublons.desktop
#
set -e

ICI="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$HOME/Applications"
DATA_DIR="$HOME/.local/share/chasse-doublons"
VENV="$DATA_DIR/venv"
DESKTOP_DIR="$HOME/.local/share/applications"
BONUS=1
[ "$1" = "--sans-bonus" ] && BONUS=0

echo "→ Installation de Chasse-Doublons v1.1…"

# 1. GTK (apt) — obligatoire
if python3 -c "import gi; gi.require_version('Gtk','3.0'); from gi.repository import Gtk" >/dev/null 2>&1; then
    echo "  ✓ GTK3 / PyGObject présents."
else
    echo "  ✗ GTK3 / PyGObject manquants. Installe-les pis relance :"
    echo "      sudo apt install python3-gi gir1.2-gtk-3.0"
    exit 1
fi

# 2. Copie de l'app
mkdir -p "$APP_DIR" "$DESKTOP_DIR" "$DATA_DIR"
cp "$ICI/chasse-doublons.py" "$APP_DIR/"
chmod +x "$APP_DIR/chasse-doublons.py"
echo "  ✓ App copiée dans : $APP_DIR/chasse-doublons.py"

# 3. venv (--system-site-packages pour voir le GTK d'apt ; pip --user est bloqué par PEP 668)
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

# 4. Modes bonus : Pillow/imagehash/numpy (photos), mutagen (audio)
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

# 5. Raccourci de menu
cat > "$DESKTOP_DIR/chasse-doublons.desktop" << DESK
[Desktop Entry]
Type=Application
Name=Chasse-Doublons
Comment=Trouveur de fichiers en double
Exec="$PY" "$APP_DIR/chasse-doublons.py"
Icon=edit-find
Categories=Utility;
Terminal=false
DESK
update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
echo "  ✓ Raccourci de menu créé."

echo ""
echo "Fini ! Cherche « Chasse-Doublons » dans ton menu,"
echo "ou lance-le avec :  \"$PY\" \"$APP_DIR/chasse-doublons.py\""
