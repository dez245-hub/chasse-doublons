# Chasse-Doublons

Petit logiciel Linux (GTK3 / Python) pour trouver les fichiers en **double**
sur un disque et en faire le ménage de façon sécuritaire.

Détection **octet pour octet** : ça pogne les vrais doublons peu importe le
format (photos, MP3, vidéos…). Aucune analyse de pixels, aucune dépendance
exotique.

---

**Télécharger :** prends `chasse-doublons.zip` dans la dernière version, page
[Releases](../../releases/latest).

---

## Contenu du pack

| Fichier | À quoi ça sert |
|---|---|
| `chasse-doublons.py` | L'application elle-même |
| `installer.sh` | L'installe + crée le raccourci de menu |
| `desinstaller.sh` | L'enlève (sans toucher à tes fichiers) |
| `README.md` | Ce document |
| `LICENSE` | La licence libre |

---

## Installation

### Le moyen facile

```bash
cd ~/Downloads
unzip -o chasse-doublons.zip
cd chasse-doublons
bash installer.sh
```

L'installeur :
- vérifie GTK3 / PyGObject (sinon il te donne la commande `apt` pis arrête) ;
- copie l'app dans `~/Applications/` ;
- crée un environnement Python à part (`~/.local/share/chasse-doublons/venv`,
  qui voit le GTK d'apt) pis y installe les librairies des modes bonus ;
- crée le raccourci de menu, qui lance l'app avec ce venv.

`bash installer.sh --sans-bonus` saute les librairies photo/audio.
Relancer l'installeur sur une install existante = mise à jour.

### Dépendances par fonction

| Fonction | Dépendance | D'où |
|---|---|---|
| L'app au complet (obligatoire) | `python3-gi`, `gir1.2-gtk-3.0` | `sudo apt install python3-gi gir1.2-gtk-3.0` |
| Le venv des modes bonus | `python3-venv` | `sudo apt install python3-venv` |
| Doublons exacts, vides, gros, vieux | rien de plus | — |
| Photos similaires / floues | `pillow`, `imagehash`, `numpy` | venv (installeur) |
| Audio : même chanson | `mutagen` | venv (installeur) |

Si une librairie bonus manque, le mode concerné le dit; le reste marche pareil.

### Le moyen manuel (si tu préfères)

```bash
python3 chasse-doublons.py
```

(Avec le `python3` du système, seuls « Doublons exacts » et les utilitaires
sont garantis; les modes bonus demandent le venv.)

---

## Utilisation

1. **Dossier** : pointe le dossier (ou le disque externe) à analyser.
   L'app descend automatiquement dans tous les sous-dossiers.
2. **Type** : *Tout*, ou cible juste *Photos* / *Audio* / *Vidéo*.
3. **Analyser** : pendant le scan, le bouton devient *Annuler*.
4. Les résultats s'affichent groupés, avec l'espace récupérable affiché en bas.
5. **Cocher tout sauf le plus récent** (ou le plus vieux) : garde une copie
   par groupe, coche le reste.
6. **Exporter la liste** : sauvegarde un `.txt` pour réviser avant d'agir.
7. **Envoyer les cochés à la corbeille** : suppression réversible.

Coche **« Supprimer aussi les dossiers vidés »** (à côté du bouton corbeille)
pour que les dossiers devenus vides après la suppression partent aussi à la
corbeille. L'app remonte automatiquement : si vider un sous-dossier rend son
parent vide à son tour, le parent est retiré aussi.

Un dossier est considéré videable s'il est **vide**, OU s'il ne contient que
des **fichiers système inutiles** (`.DS_Store`, `Thumbs.db`, `desktop.ini`,
`.directory`…). Dès qu'il reste un vrai fichier ou un sous-dossier, il est
laissé tranquille. Garde-fous : jamais la racine analysée, un point de
montage, ni un dossier protégé. Tout passe par la corbeille → réversible.

Double-clic sur un fichier → ouvre son dossier dans le gestionnaire de fichiers.

### Nettoyer un dossier d'un coup

**Clic droit** sur n'importe quel fichier dans les résultats → tu peux
**cocher (ou décocher) d'un seul coup tous les doublons situés dans ce
dossier** (et ses sous-dossiers). Pratique quand tu sais déjà quel dossier
est le « ménage à faire » : tu le coches au complet plutôt que fichier par
fichier, pis tu envoies à la corbeille.

Note : seuls les fichiers qui *sont* des doublons sont cochés — un fichier
unique dans ce dossier n'est jamais touché. Et le garde-fou reste actif : si
les deux copies d'une paire se trouvent dans le même dossier, l'app refuse
de toutes les supprimer.

### Dossiers à garder (protégés) — le moyen le plus puissant

**Le plus rapide (un seul geste) :** clic droit sur un fichier qui se trouve
dans le bon dossier → **« Garder les versions de ce dossier »**. Ça protège
ce dossier *et* coche immédiatement tous les doublons situés ailleurs. Tu
peux le refaire sur d'autres bons dossiers : ça s'accumule.

**En deux étapes (pour protéger plusieurs dossiers d'abord) :**

1. **Clic droit** sur un fichier qui se trouve dans un bon dossier →
   **« Garder ce dossier (protéger) »**. Répète pour tous tes dossiers de
   référence. La barre en bas affiche la liste des dossiers gardés.
2. Clique **« Cocher doublons hors des dossiers gardés »**.

L'app coche alors, dans chaque groupe de doublons, les copies qui sont
**ailleurs** que dans tes dossiers protégés — tout en gardant la copie
protégée. Tu envoies ensuite à la corbeille.

Deux comportements clés :

- Un fichier qui existe **seulement** hors de tes dossiers protégés (aucune
  copie à l'intérieur) n'est **pas** coché. Son groupe est laissé intact.
  → C'est exactement « garder ce que je n'ai nulle part ailleurs ».
- Idéal pour **deux dossiers d'album en double** : protège celui que tu
  veux garder, clique le bouton, pis toutes les pistes du dossier en trop
  sont cochées d'un coup — pas besoin de choisir piste par piste.

Le bouton **« Vider la liste »** réinitialise les dossiers protégés.

---

## Sécurité

- Les suppressions passent par la **corbeille** (`gio trash`), jamais un `rm`.
  Tu peux toujours récupérer.
- L'app **refuse** de supprimer toutes les copies d'un groupe : il en reste
  toujours au moins une.
- Les liens symboliques sont ignorés (pas de suppression accidentelle de cible).
- Un même fichier vu par deux chemins (lien dur, montage lié `mount --bind`)
  compte **une seule fois** : il n'est jamais présenté comme son propre doublon.
- Un **dossier gardé l'est vraiment** : même coché à la main, un fichier dans un
  dossier gardé (ou ses sous-dossiers) n'est jamais envoyé à la corbeille.
- Le nettoyage des dossiers vidés ne sort jamais du dossier analysé et ne
  touche jamais un point de montage.

---

## Comment ça marche (pour les curieux)

Pour rester rapide même sur un gros disque de backup :

1. **Groupement par taille** — quasi gratuit (juste un `stat`).
2. **Hash partiel** (8 premiers Ko) sur les tailles en double — élimine vite
   les faux positifs.
3. **Hash complet** (blake2b) sur ce qui reste — confirme que c'est identique
   octet pour octet.

Résultat : un gros vidéo n'est presque jamais lu au complet, parce que deux
vidéos différents ne partagent à peu près jamais la même taille **ET** le même
début.

---

## Modes bonus (recherche plus poussée)

En haut, le menu **Mode** donne accès à des analyses au-delà des doublons
exacts. Les modes photos/audio demandent des librairies Python optionnelles :

Elles sont installées par `installer.sh` dans le venv de l'appli
(`pip install --user` est bloqué sur Ubuntu récent, PEP 668).
Si elles manquent, le mode te le dit ; « Doublons exacts » et les
utilitaires fonctionnent sans elles.

- **Photos similaires** : trouve la même image redimensionnée, recompressée,
  ou en format différent (JPG↔PNG), via empreinte perceptuelle. Regroupe
  aussi les rafales. Les résultats montrent une **miniature** de chaque photo.
  Dans chaque groupe, la **plus nette est marquée ★ et gardée**, les autres
  sont cochées comme *suggestion* — regarde les miniatures avant de vider.
  (Seuil de regroupement ajustable via `SEUIL_SIMILAIRE`; un flou extrême peut
  sortir une photo du groupe — le mode « floues » l'attrape alors.)
- **Photos floues / ratées** : flague les photos peu nettes (variance du
  Laplacien) sur toute la collection, avec miniature et score, triées de la
  plus floue à la moins floue. C'est une **estimation** — vérifie avant de
  supprimer. Sensibilité ajustable via `SEUIL_FLOU`.
- **Audio : même chanson (garder qualité)** : regroupe les versions d'une
  même toune (par artiste/titre + durée) et **garde automatiquement la
  meilleure qualité** (lossless > bitrate élevé) ; les autres versions sont
  cochées. Ex. : tu gardes le FLAC, les MP3 128/320 sont proposés à la
  corbeille.
  **Limite connue** : le titre est normalisé (accents, « feat. », tout ce qui
  est entre parenthèses/crochets enlevé). Donc « Toune », « Toune (Remastered) »
  et « Toune (Live) » de même durée (±3 s) tombent dans le même groupe.
  Vérifie les groupes avant de vider si t'as des versions live/remaster à garder.
- **Fichiers vides** : les fichiers de 0 octet.
- **Gros fichiers** : les 300 plus gros, du plus gros au plus petit.
- **Vieux fichiers** : les 300 plus anciens, avec leur date.

Le filtre **Type** et tous les outils (clic droit, dossiers protégés,
export, corbeille, suppression des dossiers vidés) marchent aussi dans ces
modes.

---

## Désinstallation

```bash
cd ~/Downloads/chasse-doublons
bash desinstaller.sh
```

Enlève l'app, son venv et le raccourci. Tes fichiers personnels ne sont
jamais touchés.

---

## Dépannage

- **« Ce mode demande Pillow… / mutagen »** : relance `bash installer.sh`
  (pas `--sans-bonus`). Si ça échoue : `sudo apt install python3-venv`, pis relance.
- **Le raccourci lance rien** : teste dans un terminal
  `~/.local/share/chasse-doublons/venv/bin/python3 ~/Applications/chasse-doublons.py`
  pour voir l'erreur.
- **« N échec(s) » à la corbeille sur un disque externe** : le disque n'a pas de
  corbeille utilisable (droits, système de fichiers FAT/NTFS monté en lecture
  seule…). Rien n'a été effacé pour ces fichiers-là.
- **Scan lent** : monte « Taille min. » pour sauter les petits fichiers.

---

## Historique

- **v1.1** (2026-12-14) — corrections et sécurité :
  - Dossiers gardés vraiment protégés à l'envoi à la corbeille (avant : un
    fichier coché à la main dans un dossier gardé partait quand même).
  - Mode « Photos floues » : on peut maintenant jeter toutes les photos
    flaguées (avant : le garde-fou « jamais toutes les copies » bloquait tout).
  - Liens durs / montages liés comptés une seule fois.
  - Dossiers vidés : vérif réelle du point de montage et de la zone analysée
    (le LISEZ-MOI le promettait, le code le faisait pas).
  - Message du garde-fou exact (rien n'est supprimé quand il se déclenche).
  - Export .txt lisible aussi pour les modes liste (vides / gros / vieux / floues).
  - Installeur : venv `--system-site-packages` au lieu de `pip --user`
    (bloqué par PEP 668), modes bonus installés automatiquement.
- **v1.0** — version initiale (doublons exacts + modes bonus).

---

## Licence

Copyright (C) 2026 dez245

Logiciel libre sous licence **GNU GPL v3.0** — voir le fichier `LICENSE`.
Tu peux l'utiliser, le modifier pis le partager; les versions modifiées
doivent rester libres elles aussi.
