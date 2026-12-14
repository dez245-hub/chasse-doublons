#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# Chasse-Doublons — trouveur de fichiers en double pour Linux (GTK3)
# Version 1.1 (voir README.md pour les changements)
#
# Copyright (C) 2026 dez245
# Logiciel libre sous licence GNU GPL v3.0 (voir le fichier LICENSE).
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


class FenetrePrincipale(Gtk.Window):

    def __init__(self):
        super().__init__(title="Chasse-Doublons")
        self.set_default_size(900, 620)
        self.set_border_width(8)

        self.annuler = threading.Event()
        self.scan_en_cours = False
        self.dossiers_gardes = set()  # dossiers « à garder » (chemins normalisés)
        self._nettete = {}            # path -> score de netteté (mode photos)

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.add(vbox)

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
