#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Purgatör (anciennement Chasse-Doublons) — Copyright (C) 2026 DEZ245
# Logiciel libre sous GNU GPL version 3 ou ultérieure (voir LICENSE).
# Distribué SANS AUCUNE GARANTIE.
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Purgatör — trouveur de fichiers en double pour Linux (GTK3)
# Version 1.5 (voir README.md pour les changements)
#
# Stratégie de détection (rapide pis fiable) :
#   1. On groupe les fichiers par taille (gratuit, juste un stat()).
#   2. Pour les tailles qui apparaissent en double, on calcule un hash
#      PARTIEL (premiers 8 Ko) pour éliminer vite les faux positifs.
#   3. Pour ce qui reste, on calcule le hash COMPLET (blake2b) pour
#      confirmer que c'est vraiment identique octet pour octet.
#
# Les suppressions passent par la corbeille (gio trash), jamais un
# rm direct. Pis on t'empêche de supprimer TOUTES les copies d'un groupe.

import os
import threading
from collections import defaultdict

NOM_APP = "Purgatör"      # nom affiché
SLUG_APP = "purgator"     # ASCII : fichiers, venv, .desktop, dépôt
VERSION = "1.5"

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gtk, GLib, Gio, Pango, GdkPixbuf

import hashlib

CHUNK_PARTIEL = 8192          # octets lus pour le hash partiel
CHUNK_LECTURE = 1024 * 1024   # taille des blocs pour le hash complet

# Filtres par type de média (extensions en minuscules)
EXTENSIONS = {
    "Photos": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff",
               ".webp", ".heic", ".heif", ".raw", ".cr2", ".nef", ".arw",
               ".dng", ".orf", ".rw2", ".svg"},
    "Audio":  {".mp3", ".flac", ".wav", ".aac", ".ogg", ".m4a", ".wma",
               ".aiff", ".aif", ".opus", ".ape", ".wv", ".alac"},
    "Vidéo":  {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm",
               ".m4v", ".mpg", ".mpeg", ".3gp", ".ts", ".m2ts", ".vob"},
}


def hash_fichier(path, partiel=False):
    """Retourne le hash blake2b d'un fichier, ou None si illisible."""
    h = hashlib.blake2b()
    try:
        with open(path, "rb") as f:
            if partiel:
                h.update(f.read(CHUNK_PARTIEL))
            else:
                for bloc in iter(lambda: f.read(CHUNK_LECTURE), b""):
                    h.update(bloc)
    except (OSError, PermissionError):
        return None
    return h.hexdigest()


# Fichiers « poubelle » système : un dossier qui ne contient QUE ça (et aucun
# vrai fichier ni sous-dossier réel) est considéré comme videable.
FICHIERS_SYSTEME = {
    ".ds_store", "thumbs.db", "thumbs.db:encryptable", "desktop.ini",
    ".localized", "ehthumbs.db", ".directory", ".apdisk",
}


def dossier_videable(d):
    """Vrai si le dossier est vide, ou ne contient que des fichiers système
    inutiles (aucun vrai fichier, aucun sous-dossier réel)."""
    try:
        entrees = os.listdir(d)
    except OSError:
        return False
    for e in entrees:
        chemin = os.path.join(d, e)
        if os.path.isdir(chemin) and not os.path.islink(chemin):
            return False  # un sous-dossier réel bloque la suppression
        if e.lower() not in FICHIERS_SYSTEME:
            return False  # un vrai fichier bloque la suppression
    return True


def taille_lisible(n):
    """Convertit des octets en texte lisible (Ko, Mo, Go...)."""
    for unite in ("o", "Ko", "Mo", "Go", "To"):
        if abs(n) < 1024.0:
            return f"{n:3.1f} {unite}"
        n /= 1024.0
    return f"{n:.1f} Po"


# ----------------------------------------------------------------------
# Modes bonus : imports optionnels (l'app marche même s'ils manquent)
# ----------------------------------------------------------------------
try:
    from PIL import Image, ImageFilter, ImageStat
    import imagehash
    PILLOW_OK = True
except Exception:
    PILLOW_OK = False

try:
    from mutagen import File as MutagenFile
    MUTAGEN_OK = True
except Exception:
    MUTAGEN_OK = False

import re
import unicodedata

EXT_IMAGES = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff",
              ".webp", ".heic", ".heif"}
EXT_AUDIO = EXTENSIONS["Audio"]

SEUIL_SIMILAIRE = 8     # distance de Hamming max entre phash (6-10 = quasi pareil)
SEUIL_FLOU = 150        # sous ce score de netteté, on flague comme « possiblement floue »
FORMATS_LOSSLESS = {"flac", "alac", "wav", "aiff", "aif", "ape", "wv", "tak"}


# ---- Images : empreinte perceptuelle + netteté ----
def phash_val(path):
    """phash en entier 64 bits, ou None si illisible."""
    if not PILLOW_OK:
        return None
    try:
        with Image.open(path) as im:
            return int(str(imagehash.phash(im)), 16)
    except Exception:
        return None


def distance_hash(a, b):
    return bin(a ^ b).count("1")


def score_nettete(path):
    """Variance du Laplacien. Plus c'est BAS, plus c'est flou."""
    if not PILLOW_OK:
        return None
    noyau = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1)
    try:
        with Image.open(path) as im:
            g = im.convert("L")
            g.thumbnail((512, 512))
            return ImageStat.Stat(g.filter(noyau)).var[0]
    except Exception:
        return None


def analyser_image(path):
    """Ouvre l'image UNE fois et retourne (phash_entier, netteté)."""
    if not PILLOW_OK:
        return (None, None)
    noyau = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1)
    try:
        with Image.open(path) as im:
            im.load()
            h = int(str(imagehash.phash(im)), 16)
            g = im.convert("L")
            g.thumbnail((512, 512))
            net = ImageStat.Stat(g.filter(noyau)).var[0]
            return (h, net)
    except Exception:
        return (None, None)


# ---- Audio : lecture des infos + regroupement + qualité ----
def normaliser_titre(s):
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = s.lower()
    s = re.sub(r"\b(feat|ft|featuring)\b.*", "", s)
    s = re.sub(r"[\(\[].*?[\)\]]", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s


def lire_info_audio(path):
    if not MUTAGEN_OK:
        return None
    try:
        audio = MutagenFile(path, easy=True)
        if audio is None:
            return None
        tags = audio.tags or {}

        def tag(k):
            v = tags.get(k)
            if isinstance(v, list):
                v = v[0] if v else None
            return v or ""

        info = audio.info
        return {
            "path": path,
            "artist": tag("artist"),
            "title": tag("title"),
            "length": float(getattr(info, "length", 0) or 0),
            "format": os.path.splitext(path)[1].lower().lstrip("."),
            "bitrate": int(getattr(info, "bitrate", 0) or 0),
            "sample_rate": int(getattr(info, "sample_rate", 0) or 0),
            "filesize": os.path.getsize(path),
        }
    except Exception:
        return None


def score_qualite(info):
    lossless = info["format"] in FORMATS_LOSSLESS
    return (1 if lossless else 0, info["bitrate"], info["sample_rate"], info["filesize"])


def descr_qualite(info):
    if info["format"] in FORMATS_LOSSLESS:
        sr = f" {info['sample_rate'] // 1000} kHz" if info["sample_rate"] else ""
        return f"{info['format'].upper()}{sr} (lossless)"
    kb = f" {info['bitrate'] // 1000}k" if info["bitrate"] else ""
    return f"{info['format'].upper()}{kb}"


def grouper_audio(pistes, tol_sec=3):
    """Groupe par (artiste, titre) normalisés, puis sépare par durée."""
    par_cle = {}
    for p in pistes:
        titre = normaliser_titre(p["title"]) or normaliser_titre(
            os.path.splitext(os.path.basename(p["path"]))[0]
        )
        cle = (normaliser_titre(p["artist"]), titre)
        par_cle.setdefault(cle, []).append(p)

    groupes = []
    for membres in par_cle.values():
        membres.sort(key=lambda x: x["length"])
        cluster = []
        for m in membres:
            if cluster and (m["length"] - cluster[-1]["length"]) > tol_sec:
                if len(cluster) > 1:
                    groupes.append(cluster)
                cluster = []
            cluster.append(m)
        if len(cluster) > 1:
            groupes.append(cluster)
    return groupes


def meilleur_qualite(groupe):
    return max(range(len(groupe)), key=lambda i: score_qualite(groupe[i]))


# Colonnes du TreeStore
COL_COCHE   = 0   # bool  — case à cocher (suppression)
COL_TEXTE   = 1   # str   — chemin ou en-tête de groupe
COL_TAILLE  = 2   # str   — taille lisible
COL_VISIBLE = 3   # bool  — la case à cocher est-elle affichée (fichiers oui, groupes non)
COL_PATH    = 4   # str   — chemin réel (vide pour un groupe)
COL_POIDS   = 5   # int   — Pango weight (gras pour les groupes)
COL_PIXBUF  = 6   # Pixbuf — miniature (pour les modes photos), None sinon


# ============================================================================
# Branding : emblème Athanor (or #A68A4B) + nom en UnifrakturCook.
# PNG embarqués en base64 pour garder l'appli en un seul fichier. Si une image
# est vide ou illisible, l'appli démarre pareil, juste sans bandeau/icône.
# ============================================================================
LOGO_PNG_B64 = (
    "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"
    "c7Zt28C+kyzRunWr3bu3tm7dSqFQTJs2+eTJw59//h9zrUN33I+9evWqV68eAGDmzOmrVi2tUaNG7dq1//GPd86ePf7+++9ysKNe"
    "dsGkp6QIXTWiT59eO3ZsadSoIQBAoVD87W+v79ixxbpIk1NgniQWcOsksX9QLn533is0jRgxQiSPvvr165uPifkqjQjhkI9dvX5N"
    "mJ5s2bLF4TYe4WOetKkABgAUlMkc8jGGpQxzJc0XxN0CDrOeIYQAgOaNaqmUfnSqMkWhAD/yYX55wRMNhBAjkUzol8w7GcHFvHOf"
    "kccjzGV6MQIQwoInmof55QF+5PPVGaxS+jVvVMt0+cxhL//Yi9C6dWsv7bloqwLRtY3Ye9xLS8scbrN589bNm7c61Y3ERNuLV/7+"
    "/osW/RYa+sKrrVAoJk+ecOzYgXnzvre3F42OHTsqlcrFi38zj7Hx9/efNm3ysWMHf/rp2yZNGrPp2FdffW76s3HjRjt3bnnllVmE"
    "LdXVrl07L1nyGx1J0rJli927t/XowVuUwpgxIzdtWlunzotas3K5fPLkCSdOHPryy/86ZYo4hQMHDuTm5n7//dcff/xPknyhdB4U"
    "pHr11Tlnzhz94otP4+JiObSckNDknXfeEnK2kyT5zjtvLVkyPyhIZf59s2ZJO3ZsadOm9fDhwzk066ZJwos8nwnc/O68V2javHmz"
    "SB599+/fNx8T81UaZ8FG/NFFeCkf4+ZuFzkfs35K0Hws88pd9nzMGhZKmoBbjDvGoEOHDgnxNRHCVTryEJIkcfNeCcbAleGCfAfZ"
    "mJt3AL4w7x4+UTp7JDEbeRYyvQQEGIOb90pIsmp1BmCMEE6IrwlcVv4XJzIzM4EEN4C9HGR5OSuJj3/96z8st6QRGhpq8/uvvvrM"
    "ZiANSZLDhw/Zt2/n8uWLkpNtLz6eOnXq66+/sCiHSUMmI9PShu3fv2vZsoX2dgcAhISELF78W0BAgPmXcrn8gw/+vn79KgtXd+fO"
    "HZcuXWAeJhESErJ8+aK5c7mUhe7du7f5yf773x9+++2XNoPLZTLZhAnjjh07+PXXX9AEeuBAJxQ2HYpJ16lTZ/PmdaNG2V4fVygU"
    "kyaNP3p0/y+//OjUYr1cLv/xx2+Yw+Wdgr0TmTp1Kv0hPDx83bqVb775ms0XUFhYrXXrVuTlOb30575Jwq88nwT3gY34o6skBwMA"
    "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"
)
ICONE_PNG_B64 = (
    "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"
)
HAUTEUR_BANDEAU = 90


def pixbuf_depuis_b64(b64, hauteur=None):
    """PNG en base64 -> GdkPixbuf (redimensionné à `hauteur`), ou None. Ne lève jamais."""
    if not b64:
        return None
    try:
        import base64
        loader = GdkPixbuf.PixbufLoader.new_with_type("png")
        loader.write(base64.b64decode(b64))
        loader.close()
        pb = loader.get_pixbuf()
        if pb is not None and hauteur and pb.get_height() != hauteur:
            largeur = max(1, round(pb.get_width() * hauteur / pb.get_height()))
            pb = pb.scale_simple(largeur, hauteur, GdkPixbuf.InterpType.BILINEAR)
        return pb
    except Exception:
        return None


def construire_bandeau(hauteur=HAUTEUR_BANDEAU):
    """Bandeau noir centré avec le logo, ou None si l'image manque."""
    pb = pixbuf_depuis_b64(LOGO_PNG_B64, hauteur)
    if pb is None:
        return None
    boite = Gtk.EventBox()
    boite.set_name("bandeau-athanor")
    css = Gtk.CssProvider()
    css.load_from_data(b"#bandeau-athanor { background-color: #060606; }")
    boite.get_style_context().add_provider(css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    boite.add(Gtk.Image.new_from_pixbuf(pb))
    return boite


def poser_branding(fenetre, conteneur):
    """Icône de fenêtre + bandeau en haut de `conteneur` (Gtk.Box vertical)."""
    icone = pixbuf_depuis_b64(ICONE_PNG_B64)
    if icone is not None:
        fenetre.set_icon(icone)
    bandeau = construire_bandeau()
    if bandeau is not None:
        conteneur.pack_start(bandeau, False, False, 0)


class FenetrePrincipale(Gtk.Window):

    def __init__(self):
        super().__init__(title=f"{NOM_APP} {VERSION}")
        self.set_default_size(900, 620)
        self.set_border_width(8)

        self.annuler = threading.Event()
        self.scan_en_cours = False
        self.dossiers_gardes = set()  # dossiers « à garder » (chemins normalisés)
        self._nettete = {}            # path -> score de netteté (mode photos)

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.add(vbox)
        poser_branding(self, vbox)

        # ---- Ligne 1 : sélection du dossier ----
        ligne_dossier = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        vbox.pack_start(ligne_dossier, False, False, 0)

        ligne_dossier.pack_start(Gtk.Label(label="Dossier :"), False, False, 0)

        self.btn_dossier = Gtk.FileChooserButton(
            title="Choisis un dossier à analyser",
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        self.btn_dossier.set_current_folder(os.path.expanduser("~"))
        ligne_dossier.pack_start(self.btn_dossier, True, True, 0)

        # ---- Ligne 2 : options ----
        ligne_options = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        vbox.pack_start(ligne_options, False, False, 0)

        ligne_options.pack_start(Gtk.Label(label="Mode :"), False, False, 0)
        self.combo_mode = Gtk.ComboBoxText()
        for label in ("Doublons exacts", "Photos similaires",
                      "Photos floues / ratées",
                      "Audio : même chanson (garder qualité)",
                      "Fichiers vides", "Gros fichiers", "Vieux fichiers"):
            self.combo_mode.append_text(label)
        self.combo_mode.set_active(0)
        ligne_options.pack_start(self.combo_mode, False, False, 0)

        ligne_options.pack_start(Gtk.Label(label="Type :"), False, False, 0)
        self.combo_type = Gtk.ComboBoxText()
        for label in ("Tout", "Photos", "Audio", "Vidéo"):
            self.combo_type.append_text(label)
        self.combo_type.set_active(0)
        ligne_options.pack_start(self.combo_type, False, False, 0)

        self.chk_caches = Gtk.CheckButton(label="Inclure les fichiers cachés")
        ligne_options.pack_start(self.chk_caches, False, False, 0)

        ligne_options.pack_start(Gtk.Label(label="Ignorer < "), False, False, 0)
        self.spin_min = Gtk.SpinButton.new_with_range(0, 1024 * 1024, 1)
        self.spin_min.set_value(1)  # par défaut, on saute les fichiers de moins de 1 Ko
        ligne_options.pack_start(self.spin_min, False, False, 0)
        ligne_options.pack_start(Gtk.Label(label="Ko"), False, False, 0)

        self.btn_scan = Gtk.Button(label="Analyser")
        self.btn_scan.connect("clicked", self.on_scan)
        ligne_options.pack_end(self.btn_scan, False, False, 0)

        # ---- Barre de progression ----
        self.progress = Gtk.ProgressBar()
        self.progress.set_show_text(True)
        self.progress.set_text("Prêt")
        vbox.pack_start(self.progress, False, False, 0)

        # ---- Arbre des résultats ----
        self.store = Gtk.TreeStore(bool, str, str, bool, str, int, GdkPixbuf.Pixbuf)
        self.tree = Gtk.TreeView(model=self.store)
        self.tree.connect("row-activated", self.on_double_clic)
        self.tree.connect("button-press-event", self.on_clic_droit)

        rend_coche = Gtk.CellRendererToggle()
        rend_coche.connect("toggled", self.on_coche)
        col_coche = Gtk.TreeViewColumn("", rend_coche, active=COL_COCHE, visible=COL_VISIBLE)
        self.tree.append_column(col_coche)

        rend_img = Gtk.CellRendererPixbuf()
        col_img = Gtk.TreeViewColumn("", rend_img, pixbuf=COL_PIXBUF)
        self.tree.append_column(col_img)

        rend_txt = Gtk.CellRendererText()
        rend_txt.set_property("ellipsize", Pango.EllipsizeMode.MIDDLE)
        col_txt = Gtk.TreeViewColumn("Fichier", rend_txt, text=COL_TEXTE, weight=COL_POIDS)
        col_txt.set_expand(True)
        self.tree.append_column(col_txt)

        rend_taille = Gtk.CellRendererText()
        col_taille = Gtk.TreeViewColumn("Taille", rend_taille, text=COL_TAILLE)
        self.tree.append_column(col_taille)

        defil = Gtk.ScrolledWindow()
        defil.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        defil.add(self.tree)
        vbox.pack_start(defil, True, True, 0)

        # ---- Ligne « dossiers à garder » (protégés) ----
        ligne_garder = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        vbox.pack_start(ligne_garder, False, False, 0)

        self.lbl_gardes = Gtk.Label(label="Dossiers gardés : aucun")
        self.lbl_gardes.set_xalign(0.0)
        self.lbl_gardes.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        ligne_garder.pack_start(self.lbl_gardes, True, True, 0)

        btn_vider_gardes = Gtk.Button(label="Vider la liste")
        btn_vider_gardes.connect("clicked", self.on_vider_gardes)
        ligne_garder.pack_start(btn_vider_gardes, False, False, 0)

        btn_cocher_hors = Gtk.Button(label="Cocher doublons hors des dossiers gardés")
        btn_cocher_hors.connect("clicked", self.on_cocher_hors_gardes)
        ligne_garder.pack_start(btn_cocher_hors, False, False, 0)

        # ---- Ligne du bas : helpers de sélection + suppression ----
        ligne_bas = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        vbox.pack_start(ligne_bas, False, False, 0)

        btn_garde_recent = Gtk.Button(label="Cocher tout sauf le plus récent")
        btn_garde_recent.connect("clicked", self.on_garder, "recent")
        ligne_bas.pack_start(btn_garde_recent, False, False, 0)

        btn_garde_vieux = Gtk.Button(label="Cocher tout sauf le plus vieux")
        btn_garde_vieux.connect("clicked", self.on_garder, "vieux")
        ligne_bas.pack_start(btn_garde_vieux, False, False, 0)

        btn_decocher = Gtk.Button(label="Tout décocher")
        btn_decocher.connect("clicked", self.on_decocher)
        ligne_bas.pack_start(btn_decocher, False, False, 0)

        btn_export = Gtk.Button(label="Exporter la liste")
        btn_export.connect("clicked", self.on_exporter)
        ligne_bas.pack_start(btn_export, False, False, 0)

        self.btn_supprimer = Gtk.Button(label="Envoyer les cochés à la corbeille")
        self.btn_supprimer.get_style_context().add_class("destructive-action")
        self.btn_supprimer.connect("clicked", self.on_supprimer)
        ligne_bas.pack_end(self.btn_supprimer, False, False, 0)

        self.chk_dossiers_vides = Gtk.CheckButton(label="Supprimer aussi les dossiers vidés")
        self.chk_dossiers_vides.set_tooltip_text(
            "Envoie aussi à la corbeille les dossiers devenus vides — y compris "
            "ceux qui ne contiennent que des fichiers système inutiles "
            "(.DS_Store, Thumbs.db, desktop.ini…)."
        )
        ligne_bas.pack_end(self.chk_dossiers_vides, False, False, 0)

        self.lbl_resume = Gtk.Label(label="")
        self.lbl_resume.set_xalign(0.0)
        vbox.pack_start(self.lbl_resume, False, False, 0)

    # ------------------------------------------------------------------
    # Analyse
    # ------------------------------------------------------------------
    def on_scan(self, _bouton):
        if self.scan_en_cours:
            self.annuler.set()  # le bouton sert d'Annuler pendant un scan
            return

        dossier = self.btn_dossier.get_filename()
        if not dossier or not os.path.isdir(dossier):
            self.dialogue("Choisis un dossier valide d'abord.")
            return

        mode = self.combo_mode.get_active_text()

        # Vérification des dépendances selon le mode
        if mode in ("Photos similaires", "Photos floues / ratées") and not PILLOW_OK:
            self.dialogue("Ce mode demande Pillow + imagehash.\n\n"
                          "Relance l'installeur du pack (bash installer.sh) : il "
                          "les installe dans l'environnement de l'appli.")
            return
        if mode == "Audio : même chanson (garder qualité)" and not MUTAGEN_OK:
            self.dialogue("Ce mode demande mutagen.\n\n"
                          "Relance l'installeur du pack (bash installer.sh) : il "
                          "l'installe dans l'environnement de l'appli.")
            return

        self.store.clear()
        self.lbl_resume.set_text("")
        self.annuler.clear()
        self.scan_en_cours = True
        self.btn_scan.set_label("Annuler")

        inclure_caches = self.chk_caches.get_active()
        categorie = self.combo_type.get_active_text()
        exts = EXTENSIONS.get(categorie)

        cibles = {
            "Doublons exacts": lambda: self.travail_exact(
                dossier, int(self.spin_min.get_value()) * 1024, inclure_caches, exts),
            "Photos similaires": lambda: self.travail_similaires(dossier, inclure_caches),
            "Photos floues / ratées": lambda: self.travail_floues(dossier, inclure_caches),
            "Audio : même chanson (garder qualité)": lambda: self.travail_audio(
                dossier, inclure_caches),
            "Fichiers vides": lambda: self.travail_utilitaire(
                dossier, inclure_caches, exts, "vides"),
            "Gros fichiers": lambda: self.travail_utilitaire(
                dossier, inclure_caches, exts, "gros"),
            "Vieux fichiers": lambda: self.travail_utilitaire(
                dossier, inclure_caches, exts, "vieux"),
        }
        threading.Thread(target=cibles[mode], daemon=True).start()

    def _lister_fichiers(self, racine, inclure_caches, exts, min_octets=0):
        """Inventaire récursif. Retourne [(path, stat)] ou None si annulé."""
        out = []
        nb = 0
        vus = set()  # (st_dev, st_ino) : un même fichier vu par 2 chemins compte une fois
        for dirpath, dirnames, filenames in os.walk(racine):
            if self.annuler.is_set():
                return None
            if not inclure_caches:
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for nom in filenames:
                if not inclure_caches and nom.startswith("."):
                    continue
                if exts is not None and os.path.splitext(nom)[1].lower() not in exts:
                    continue
                fp = os.path.join(dirpath, nom)
                if os.path.islink(fp):
                    continue
                try:
                    st = os.stat(fp)
                except OSError:
                    continue
                if st.st_size < min_octets:
                    continue
                if (st.st_dev, st.st_ino) in vus:
                    continue  # lien dur / montage lié : même donnée, pas un doublon
                vus.add((st.st_dev, st.st_ino))
                out.append((fp, st))
                nb += 1
                if nb % 200 == 0:
                    GLib.idle_add(self._maj_progress, -1.0, f"Inventaire… {nb} fichiers")
        return out

    def _miniature(self, path, taille=72):
        try:
            return GdkPixbuf.Pixbuf.new_from_file_at_scale(path, taille, taille, True)
        except Exception:
            return None

    # ---- Mode : photos similaires ----
    def travail_similaires(self, racine, inclure_caches):
        fichiers = self._lister_fichiers(racine, inclure_caches, EXT_IMAGES)
        if fichiers is None:
            return self._fin_scan(annule=True)
        self._nettete = {}
        items = []  # (path, size, phash, netteté)
        total = max(len(fichiers), 1)
        for i, (fp, st) in enumerate(fichiers):
            if self.annuler.is_set():
                return self._fin_scan(annule=True)
            h, net = analyser_image(fp)
            if h is not None:
                items.append((fp, st.st_size, h, net if net is not None else 0.0))
                self._nettete[fp] = net if net is not None else 0.0
            if i % 20 == 0:
                GLib.idle_add(self._maj_progress, (i / total) * 0.75,
                              f"Empreintes… {i}/{total}")

        groupes = []
        utilises = [False] * len(items)
        for i in range(len(items)):
            if self.annuler.is_set():
                return self._fin_scan(annule=True)
            if utilises[i]:
                continue
            grp = [items[i]]
            utilises[i] = True
            for j in range(i + 1, len(items)):
                if not utilises[j] and distance_hash(items[i][2], items[j][2]) <= SEUIL_SIMILAIRE:
                    grp.append(items[j])
                    utilises[j] = True
            if len(grp) > 1:
                groupes.append(grp)
            if i % 50 == 0:
                GLib.idle_add(self._maj_progress, 0.75 + (i / total) * 0.25,
                              "Regroupement…")

        repr_g = []
        for grp in groupes:
            grp.sort(key=lambda x: x[3], reverse=True)  # la plus nette en premier
            fichiers_r = []
            for k, (fp, size, _h, net) in enumerate(grp):
                etoile = "★ " if k == 0 else ""
                fichiers_r.append({
                    "path": fp,
                    "texte": f"{etoile}{fp}",
                    "taille_txt": f"{taille_lisible(size)} · netteté {net:.0f}",
                    "cocher": (k != 0),  # tout coché SAUF la plus nette (★)
                })
            repr_g.append({"entete": f"{len(grp)} images similaires",
                           "taille_txt": "", "fichiers": fichiers_r})
        resume = (f"{len(repr_g)} groupe(s) d'images similaires. La plus nette (★) "
                  f"est gardée; les autres sont cochées comme SUGGESTION — regarde "
                  f"les miniatures avant de vider.")
        GLib.idle_add(self._afficher_groupes, repr_g, resume,
                      "Aucune image similaire trouvée 🎉")

    # ---- Mode : photos floues / ratées ----
    def travail_floues(self, racine, inclure_caches):
        fichiers = self._lister_fichiers(racine, inclure_caches, EXT_IMAGES)
        if fichiers is None:
            return self._fin_scan(annule=True)
        flagees = []
        total = max(len(fichiers), 1)
        for i, (fp, st) in enumerate(fichiers):
            if self.annuler.is_set():
                return self._fin_scan(annule=True)
            s = score_nettete(fp)
            if s is not None and s < SEUIL_FLOU:
                flagees.append((fp, st.st_size, s))
            if i % 20 == 0:
                GLib.idle_add(self._maj_progress, i / total, f"Analyse netteté… {i}/{total}")

        flagees.sort(key=lambda x: x[2])  # la plus floue en premier
        fichiers_r = [{"path": fp, "texte": fp,
                       "taille_txt": f"netteté {s:.0f}", "cocher": False}
                      for fp, size, s in flagees]
        # Liste plate (pas un groupe de copies) : sinon le garde-fou « jamais
        # toutes les copies » empêchait de jeter toutes les photos floues.
        repr_g = [{"entete": None, "fichiers": fichiers_r}] if flagees else []
        resume = (f"{len(flagees)} photo(s) sous le seuil de netteté ({SEUIL_FLOU}), "
                  f"triées de la plus floue à la moins floue. C'est une ESTIMATION — "
                  f"vérifie avant.")
        GLib.idle_add(self._afficher_groupes, repr_g, resume,
                      "Aucune photo floue détectée 🎉")

    # ---- Mode : audio, même chanson (garder la meilleure qualité) ----
    def travail_audio(self, racine, inclure_caches):
        fichiers = self._lister_fichiers(racine, inclure_caches, EXT_AUDIO)
        if fichiers is None:
            return self._fin_scan(annule=True)
        pistes = []
        total = max(len(fichiers), 1)
        for i, (fp, st) in enumerate(fichiers):
            if self.annuler.is_set():
                return self._fin_scan(annule=True)
            info = lire_info_audio(fp)
            if info:
                pistes.append(info)
            if i % 20 == 0:
                GLib.idle_add(self._maj_progress, i / total, f"Lecture des tags… {i}/{total}")

        groupes = grouper_audio(pistes)
        repr_g = []
        for grp in groupes:
            b = meilleur_qualite(grp)
            fichiers_r = []
            for k, m in enumerate(grp):
                fichiers_r.append({
                    "path": m["path"],
                    "texte": f"{m['path']}   [{descr_qualite(m)}]",
                    "taille_txt": taille_lisible(m["filesize"]),
                    "cocher": (k != b),  # tout coché SAUF la meilleure qualité
                })
            titre = f"{grp[b]['artist']} – {grp[b]['title']}".strip(" –")
            if not titre:
                titre = os.path.basename(grp[b]["path"])
            repr_g.append({"entete": f"{titre}   ({len(grp)} versions)",
                           "taille_txt": "", "fichiers": fichiers_r})
        resume = (f"{len(repr_g)} chanson(s) en plusieurs versions. La meilleure "
                  f"qualité de chaque groupe est GARDÉE (décochée) automatiquement.")
        GLib.idle_add(self._afficher_groupes, repr_g, resume,
                      "Aucune chanson en double détectée 🎉")

    # ---- Mode : utilitaires (vides / gros / vieux) ----
    def travail_utilitaire(self, racine, inclure_caches, exts, quoi):
        fichiers = self._lister_fichiers(racine, inclure_caches, exts, min_octets=0)
        if fichiers is None:
            return self._fin_scan(annule=True)

        if quoi == "vides":
            sel = [(fp, st) for fp, st in fichiers if st.st_size == 0]
            sel.sort(key=lambda x: x[0])
            fichiers_r = [{"path": fp, "texte": fp, "taille_txt": "0 o", "cocher": False}
                          for fp, st in sel]
            resume = f"{len(sel)} fichier(s) vide(s) (0 octet)."
            vide_txt = "Aucun fichier vide 🎉"
        elif quoi == "gros":
            sel = sorted(fichiers, key=lambda x: x[1].st_size, reverse=True)[:300]
            fichiers_r = [{"path": fp, "texte": fp,
                           "taille_txt": taille_lisible(st.st_size), "cocher": False}
                          for fp, st in sel]
            resume = f"Les {len(sel)} plus gros fichiers (du plus gros au plus petit)."
            vide_txt = "Aucun fichier trouvé."
        else:  # vieux
            sel = sorted(fichiers, key=lambda x: x[1].st_mtime)[:300]
            import datetime
            fichiers_r = []
            for fp, st in sel:
                d = datetime.date.fromtimestamp(st.st_mtime).isoformat()
                fichiers_r.append({"path": fp, "texte": f"{fp}   (modifié {d})",
                                   "taille_txt": taille_lisible(st.st_size), "cocher": False})
            resume = f"Les {len(sel)} fichiers les plus anciens (du plus vieux au plus récent)."
            vide_txt = "Aucun fichier trouvé."

        repr_g = [{"entete": None, "fichiers": fichiers_r}] if fichiers_r else []
        GLib.idle_add(self._afficher_groupes, repr_g, resume, vide_txt)

    def _afficher_groupes(self, groupes, resume, vide_txt):
        """Affichage générique pour les modes bonus. Si entete vaut None,
        les fichiers sont ajoutés comme lignes de premier niveau (liste plate)."""
        self.store.clear()
        rien = True
        for g in groupes:
            fichiers = g.get("fichiers", [])
            if not fichiers:
                continue
            rien = False
            if g.get("entete"):
                parent = self.store.append(
                    None, [False, g["entete"], g.get("taille_txt", ""),
                           False, "", Pango.Weight.BOLD, None])
                for f in fichiers:
                    ext = os.path.splitext(f["path"])[1].lower()
                    pix = self._miniature(f["path"]) if ext in EXT_IMAGES else None
                    self.store.append(parent, [bool(f.get("cocher")), f["texte"],
                                               f.get("taille_txt", ""), True,
                                               f["path"], Pango.Weight.NORMAL, pix])
            else:
                for f in fichiers:
                    ext = os.path.splitext(f["path"])[1].lower()
                    pix = self._miniature(f["path"]) if ext in EXT_IMAGES else None
                    self.store.append(None, [bool(f.get("cocher")), f["texte"],
                                             f.get("taille_txt", ""), True,
                                             f["path"], Pango.Weight.NORMAL, pix])
        self.tree.expand_all()
        if not rien:
            self.lbl_resume.set_text(resume)
        self._fin_scan(aucun=rien, aucun_txt=vide_txt)
        return False

    def travail_exact(self, racine, min_octets, inclure_caches, exts):
        # Phase 1 : regrouper par taille
        par_taille = defaultdict(list)
        nb_vus = 0
        vus = set()  # (st_dev, st_ino) : voir _lister_fichiers
        for dirpath, dirnames, filenames in os.walk(racine):
            if self.annuler.is_set():
                return self._fin_scan(annule=True)
            if not inclure_caches:
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for nom in filenames:
                if not inclure_caches and nom.startswith("."):
                    continue
                if exts is not None and os.path.splitext(nom)[1].lower() not in exts:
                    continue
                fp = os.path.join(dirpath, nom)
                if os.path.islink(fp):
                    continue
                try:
                    st = os.stat(fp)
                except OSError:
                    continue
                if st.st_size < min_octets:
                    continue
                if (st.st_dev, st.st_ino) in vus:
                    continue  # lien dur / montage lié : même donnée, pas un doublon
                vus.add((st.st_dev, st.st_ino))
                par_taille[st.st_size].append(fp)
                nb_vus += 1
                if nb_vus % 200 == 0:
                    GLib.idle_add(self._maj_progress, -1.0,
                                  f"Inventaire… {nb_vus} fichiers")

        # On garde juste les groupes de taille avec au moins 2 fichiers
        candidats = [f for grp in par_taille.values() if len(grp) > 1 for f in grp]
        total = len(candidats)
        if total == 0:
            return self._fin_scan(aucun=True)

        # Phase 2 : hash partiel
        par_partiel = defaultdict(list)
        fait = 0
        for taille, fichiers in par_taille.items():
            if len(fichiers) < 2:
                continue
            for fp in fichiers:
                if self.annuler.is_set():
                    return self._fin_scan(annule=True)
                hp = hash_fichier(fp, partiel=True)
                if hp is not None:
                    par_partiel[(taille, hp)].append(fp)
                fait += 1
                if fait % 50 == 0:
                    GLib.idle_add(self._maj_progress, fait / (total * 2),
                                  f"Pré-analyse… {fait}/{total}")

        # Phase 3 : hash complet sur ce qui reste suspect
        par_hash = defaultdict(list)
        a_confirmer = [f for grp in par_partiel.values() if len(grp) > 1 for f in grp]
        total2 = max(len(a_confirmer), 1)
        fait2 = 0
        for cle, fichiers in par_partiel.items():
            if len(fichiers) < 2:
                continue
            taille = cle[0]
            for fp in fichiers:
                if self.annuler.is_set():
                    return self._fin_scan(annule=True)
                hc = hash_fichier(fp, partiel=False)
                if hc is not None:
                    par_hash[(taille, hc)].append(fp)
                fait2 += 1
                if fait2 % 20 == 0:
                    GLib.idle_add(self._maj_progress, 0.5 + (fait2 / total2) / 2,
                                  f"Confirmation… {fait2}/{total2}")

        # Construction des groupes de doublons
        groupes = [(cle[0], fichiers) for cle, fichiers in par_hash.items()
                   if len(fichiers) > 1]
        GLib.idle_add(self._afficher_resultats, groupes)

    def _afficher_resultats(self, groupes):
        self.store.clear()
        gaspille = 0
        nb_doublons = 0
        # tri : les plus gros groupes / fichiers en premier
        groupes.sort(key=lambda g: g[0] * (len(g[1]) - 1), reverse=True)
        for taille, fichiers in groupes:
            gaspille += taille * (len(fichiers) - 1)
            nb_doublons += len(fichiers) - 1
            entete = f"{len(fichiers)} copies — {taille_lisible(taille)} chacune"
            parent = self.store.append(
                None, [False, entete, taille_lisible(taille * (len(fichiers) - 1)),
                       False, "", Pango.Weight.BOLD, None]
            )
            for fp in sorted(fichiers):
                self.store.append(
                    parent, [False, fp, taille_lisible(taille), True, fp,
                             Pango.Weight.NORMAL, None]
                )
        self.tree.expand_all()
        if groupes:
            self.lbl_resume.set_text(
                f"{len(groupes)} groupes de doublons · {nb_doublons} fichiers "
                f"redondants · {taille_lisible(gaspille)} récupérables."
            )
        self._fin_scan(aucun=not groupes)
        return False

    def _maj_progress(self, fraction, texte):
        if fraction < 0:
            self.progress.pulse()
        else:
            self.progress.set_fraction(min(fraction, 1.0))
        self.progress.set_text(texte)
        return False

    def _fin_scan(self, annule=False, aucun=False, aucun_txt="Aucun doublon trouvé 🎉"):
        def fini():
            self.scan_en_cours = False
            self.btn_scan.set_label("Analyser")
            self.progress.set_fraction(1.0 if not annule else 0.0)
            if annule:
                self.progress.set_text("Annulé")
            elif aucun:
                self.progress.set_text(aucun_txt)
            else:
                self.progress.set_text("Terminé")
            return False
        GLib.idle_add(fini)

    # ------------------------------------------------------------------
    # Interactions sur l'arbre
    # ------------------------------------------------------------------
    def on_coche(self, _rend, chemin):
        it = self.store.get_iter(chemin)
        if not self.store.get_value(it, COL_VISIBLE):
            return  # c'est un en-tête de groupe, pas une case
        self.store.set_value(it, COL_COCHE, not self.store.get_value(it, COL_COCHE))

    def ouvrir_dossier(self, dossier):
        try:
            Gio.AppInfo.launch_default_for_uri(
                Gio.File.new_for_path(dossier).get_uri(), None
            )
        except Exception:
            pass

    def on_double_clic(self, _tree, chemin, _col):
        it = self.store.get_iter(chemin)
        path = self.store.get_value(it, COL_PATH)
        if path:
            self.ouvrir_dossier(os.path.dirname(path))

    def on_clic_droit(self, tree, event):
        if event.button != 3:  # uniquement le bouton droit
            return False
        info = tree.get_path_at_pos(int(event.x), int(event.y))
        if not info:
            return False
        chemin = info[0]
        it = self.store.get_iter(chemin)
        path_fichier = self.store.get_value(it, COL_PATH)
        if not path_fichier:  # c'est un en-tête de groupe, pas un fichier
            return False
        tree.get_selection().select_path(chemin)
        dossier = os.path.dirname(path_fichier)
        nom_court = os.path.basename(dossier) or dossier

        menu = Gtk.Menu()
        mi_garder_versions = Gtk.MenuItem(
            label=f"Garder les versions de « {nom_court} »"
        )
        mi_garder_versions.connect(
            "activate", lambda *_: self.garder_versions(dossier)
        )
        menu.append(mi_garder_versions)
        menu.append(Gtk.SeparatorMenuItem())
        mi_cocher = Gtk.MenuItem(label=f"Cocher les doublons dans « {nom_court} »")
        mi_cocher.connect("activate", lambda *_: self.cocher_dossier(dossier, True))
        menu.append(mi_cocher)
        mi_decocher = Gtk.MenuItem(label=f"Décocher les doublons dans « {nom_court} »")
        mi_decocher.connect("activate", lambda *_: self.cocher_dossier(dossier, False))
        menu.append(mi_decocher)
        menu.append(Gtk.SeparatorMenuItem())
        if os.path.normpath(dossier) in self.dossiers_gardes:
            mi_garder = Gtk.MenuItem(label=f"Ne plus garder « {nom_court} »")
            mi_garder.connect("activate", lambda *_: self.garder_dossier(dossier, False))
        else:
            mi_garder = Gtk.MenuItem(label=f"Garder « {nom_court} » (protéger)")
            mi_garder.connect("activate", lambda *_: self.garder_dossier(dossier, True))
        menu.append(mi_garder)
        menu.append(Gtk.SeparatorMenuItem())
        mi_ouvrir = Gtk.MenuItem(label="Ouvrir ce dossier")
        mi_ouvrir.connect("activate", lambda *_: self.ouvrir_dossier(dossier))
        menu.append(mi_ouvrir)
        menu.show_all()
        menu.popup_at_pointer(event)
        return True

    def cocher_dossier(self, dossier, valeur):
        """(Dé)coche tous les fichiers doublons situés dans ce dossier ou
        un de ses sous-dossiers."""
        cible = os.path.normpath(dossier)
        prefixe = cible + os.sep
        n = 0

        def recur(it):
            nonlocal n
            while it is not None:
                if self.store.get_value(it, COL_VISIBLE):
                    p = os.path.normpath(self.store.get_value(it, COL_PATH))
                    if p == cible or p.startswith(prefixe):
                        self.store.set_value(it, COL_COCHE, valeur)
                        n += 1
                recur(self.store.iter_children(it))
                it = self.store.iter_next(it)

        recur(self.store.get_iter_first())
        action = "cochés" if valeur else "décochés"
        self.lbl_resume.set_text(
            f"{n} doublon(s) {action} dans « {os.path.basename(cible) or cible} »."
        )

    # ------------------------------------------------------------------
    # Dossiers protégés (« à garder »)
    # ------------------------------------------------------------------
    def garder_dossier(self, dossier, valeur):
        d = os.path.normpath(dossier)
        if valeur:
            self.dossiers_gardes.add(d)
        else:
            self.dossiers_gardes.discard(d)
        self._maj_lbl_gardes()

    def garder_versions(self, dossier):
        """En un geste : protège ce dossier, puis coche tous les doublons
        situés ailleurs (en gardant les copies de ce dossier)."""
        self.garder_dossier(dossier, True)
        self.on_cocher_hors_gardes(None)

    def on_vider_gardes(self, _bouton):
        self.dossiers_gardes.clear()
        self._maj_lbl_gardes()

    def _maj_lbl_gardes(self):
        if not self.dossiers_gardes:
            self.lbl_gardes.set_text("Dossiers gardés : aucun")
            self.lbl_gardes.set_tooltip_text(None)
        else:
            noms = ", ".join(sorted(os.path.basename(d) or d
                                    for d in self.dossiers_gardes))
            self.lbl_gardes.set_text(
                f"Dossiers gardés ({len(self.dossiers_gardes)}) : {noms}"
            )
            self.lbl_gardes.set_tooltip_text("\n".join(sorted(self.dossiers_gardes)))

    def _sous_un_garde(self, path):
        """Vrai si le fichier est dans un dossier protégé (ou un sous-dossier)."""
        p = os.path.normpath(path)
        for d in self.dossiers_gardes:
            if p == d or p.startswith(d + os.sep):
                return True
        return False

    def on_cocher_hors_gardes(self, _bouton):
        """Pour chaque groupe ayant au moins une copie dans un dossier protégé,
        coche les copies qui sont AILLEURS. Les groupes sans copie protégée
        sont laissés intacts (décision manuelle)."""
        if not self.dossiers_gardes:
            self.dialogue("Aucun dossier gardé.\n\nClic droit sur un fichier → "
                          "« Garder ce dossier » pour désigner les dossiers à "
                          "conserver (ton classement propre, l'album à garder…).")
            return

        n = 0
        ignores = 0
        parent = self.store.get_iter_first()
        while parent is not None:
            enfants = []
            enf = self.store.iter_children(parent)
            while enf is not None:
                enfants.append(enf)
                enf = self.store.iter_next(enf)

            a_une_copie_protegee = any(
                self._sous_un_garde(self.store.get_value(e, COL_PATH))
                for e in enfants
            )
            if a_une_copie_protegee:
                for e in enfants:
                    protege = self._sous_un_garde(self.store.get_value(e, COL_PATH))
                    self.store.set_value(e, COL_COCHE, not protege)
                    if not protege:
                        n += 1
            else:
                ignores += 1
            parent = self.store.iter_next(parent)

        msg = f"{n} doublon(s) coché(s) hors des dossiers gardés."
        if ignores:
            msg += (f" {ignores} groupe(s) sans copie dans un dossier gardé "
                    f"laissé(s) intact(s).")
        self.lbl_resume.set_text(msg)

    def on_garder(self, _bouton, mode):
        """Coche tout sauf le fichier le plus récent (ou vieux) de chaque groupe."""
        parent = self.store.get_iter_first()
        while parent is not None:
            enfants = []
            enf = self.store.iter_children(parent)
            while enf is not None:
                p = self.store.get_value(enf, COL_PATH)
                try:
                    mtime = os.path.getmtime(p)
                except OSError:
                    mtime = 0
                enfants.append((enf, mtime))
                enf = self.store.iter_next(enf)
            if enfants:
                if mode == "recent":
                    garder = max(enfants, key=lambda x: x[1])[0]
                else:
                    garder = min(enfants, key=lambda x: x[1])[0]
                for enf, _ in enfants:
                    meme = (self.store.get_path(enf) == self.store.get_path(garder))
                    self.store.set_value(enf, COL_COCHE, not meme)
            parent = self.store.iter_next(parent)

    def on_decocher(self, _bouton):
        def recur(it):
            while it is not None:
                if self.store.get_value(it, COL_VISIBLE):
                    self.store.set_value(it, COL_COCHE, False)
                recur(self.store.iter_children(it))
                it = self.store.iter_next(it)
        recur(self.store.get_iter_first())

    # ------------------------------------------------------------------
    # Suppression (corbeille)
    # ------------------------------------------------------------------
    def on_supprimer(self, _bouton):
        a_supprimer = []
        danger = False
        parent = self.store.get_iter_first()
        while parent is not None:
            if self.store.iter_has_child(parent):
                # Groupe (doublons exacts / similaires / audio)
                enfants = []
                coches = []
                enf = self.store.iter_children(parent)
                while enf is not None:
                    enfants.append(enf)
                    if self.store.get_value(enf, COL_COCHE):
                        coches.append(self.store.get_value(enf, COL_PATH))
                    enf = self.store.iter_next(enf)
                # garde-fou : jamais supprimer toutes les copies d'un groupe
                if enfants and len(coches) >= len(enfants):
                    danger = True
                else:
                    a_supprimer.extend(coches)
            else:
                # Fichier de premier niveau (modes vides / gros / vieux)
                if (self.store.get_value(parent, COL_VISIBLE)
                        and self.store.get_value(parent, COL_COCHE)):
                    a_supprimer.append(self.store.get_value(parent, COL_PATH))
            parent = self.store.iter_next(parent)

        if danger:
            self.dialogue("Dans au moins un groupe, t'as coché TOUTES les copies. "
                          "Rien n'a été envoyé à la corbeille — décoche au moins une "
                          "copie par groupe pis recommence.")
            return
        # Un dossier protégé (« à garder ») l'est vraiment : rien dedans ne part.
        proteges = [p for p in a_supprimer if self._sous_un_garde(p)]
        if proteges:
            a_supprimer = [p for p in a_supprimer if not self._sous_un_garde(p)]
        if not a_supprimer:
            self.dialogue("Rien de coché." if not proteges else
                          f"Les {len(proteges)} fichier(s) coché(s) sont dans des "
                          "dossiers gardés : rien n'a été touché.")
            return

        dlg = Gtk.MessageDialog(
            transient_for=self, modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.OK_CANCEL,
            text=f"Envoyer {len(a_supprimer)} fichier(s) à la corbeille ?",
        )
        sec = "Tu pourras les récupérer depuis la corbeille au besoin."
        if proteges:
            sec += (f"\n\n{len(proteges)} fichier(s) coché(s) dans des dossiers "
                    "gardés seront laissés tranquilles.")
        dlg.format_secondary_text(sec)
        rep = dlg.run()
        dlg.destroy()
        if rep != Gtk.ResponseType.OK:
            return

        erreurs = 0
        for path in a_supprimer:
            try:
                Gio.File.new_for_path(path).trash(None)
            except Exception:
                erreurs += 1

        msg = f"{len(a_supprimer) - erreurs} fichier(s) envoyé(s) à la corbeille."
        if erreurs:
            msg += f" {erreurs} échec(s)."
        if self.chk_dossiers_vides.get_active():
            n_dossiers = self.nettoyer_dossiers_vides(a_supprimer)
            if n_dossiers:
                msg += f" {n_dossiers} dossier(s) vidé(s) aussi à la corbeille."
        self.dialogue(msg)
        # On relance un scan pour rafraîchir
        self.on_scan(None) if not self.scan_en_cours else None

    def on_exporter(self, _bouton):
        if self.store.get_iter_first() is None:
            self.dialogue("Rien à exporter — fais une analyse d'abord.")
            return
        dlg = Gtk.FileChooserDialog(
            title="Enregistrer le rapport", transient_for=self,
            action=Gtk.FileChooserAction.SAVE,
        )
        dlg.add_button("Annuler", Gtk.ResponseType.CANCEL)
        dlg.add_button("Enregistrer", Gtk.ResponseType.OK)
        dlg.set_current_name("doublons.txt")
        rep = dlg.run()
        chemin = dlg.get_filename() if rep == Gtk.ResponseType.OK else None
        dlg.destroy()
        if not chemin:
            return

        lignes = []
        parent = self.store.get_iter_first()
        n = 0
        while parent is not None:
            if not self.store.iter_has_child(parent):
                # mode liste (vides / gros / vieux / floues) : une ligne par fichier
                lignes.append(f"{self.store.get_value(parent, COL_TEXTE)}   "
                              f"{self.store.get_value(parent, COL_TAILLE)}".rstrip())
                parent = self.store.iter_next(parent)
                continue
            n += 1
            lignes.append(f"=== Groupe {n} : {self.store.get_value(parent, COL_TEXTE)} ===")
            enf = self.store.iter_children(parent)
            while enf is not None:
                lignes.append(self.store.get_value(enf, COL_PATH))
                enf = self.store.iter_next(enf)
            lignes.append("")
            parent = self.store.iter_next(parent)

        try:
            with open(chemin, "w", encoding="utf-8") as f:
                f.write("\n".join(lignes))
            self.dialogue(f"Rapport enregistré :\n{chemin}")
        except OSError as e:
            self.dialogue(f"Échec de l'écriture : {e}")

    def nettoyer_dossiers_vides(self, fichiers_supprimes):
        """Envoie à la corbeille les dossiers devenus vides après suppression,
        en remontant tant que le parent devient vide à son tour.
        Ne touche jamais : la racine analysée, un point de montage, ni un
        dossier protégé. Un dossier n'est supprimé que s'il est RÉELLEMENT
        vide (aucun fichier, aucun sous-dossier)."""
        racine = os.path.normpath(self.btn_dossier.get_filename() or "")
        if not racine or racine == os.sep:
            return 0
        depart = {os.path.normpath(os.path.dirname(p)) for p in fichiers_supprimes}
        # du plus profond au moins profond, pour libérer les parents
        ordre = sorted(depart, key=lambda d: d.count(os.sep), reverse=True)

        n = 0
        traites = set()
        for d in ordre:
            cur = d
            while True:
                if (cur in traites or cur == racine
                        or not cur.startswith(racine + os.sep)  # hors de la zone analysée
                        or cur == os.path.dirname(cur)          # racine du système
                        or os.path.ismount(cur)                 # point de montage
                        or self._sous_un_garde(cur)):           # dossier protégé
                    break
                if not dossier_videable(cur):   # contient un vrai fichier/sous-dossier
                    break
                try:
                    Gio.File.new_for_path(cur).trash(None)
                except Exception:
                    break
                traites.add(cur)
                n += 1
                cur = os.path.dirname(cur)
        return n

    def dialogue(self, texte):
        d = Gtk.MessageDialog(
            transient_for=self, modal=True,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.OK, text=texte,
        )
        d.run()
        d.destroy()


def main():
    win = FenetrePrincipale()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
