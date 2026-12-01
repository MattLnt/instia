# RushCut

Tri, découpe et montage automatique de rushs vidéo, pour passer de 150 fichiers
bruts à un reel 9:16 publiable.

L'outil est pensé autour d'un principe : **il ne supprime jamais rien**. Il
classe, explique chaque décision, et laisse tout récupérable en un clic.

## L'application

Double-cliquez sur l'icône **RushCut** (Bureau ou menu Démarrer) : l'application
s'ouvre dans sa propre fenêtre, sur l'accueil « Vos voyages ».

- **Importer des rushs** — depuis une carte SD ou une caméra branchée (détectée
  automatiquement) ou un dossier : les vidéos sont copiées dans
  `Vidéos\RushCut\<nom du voyage>`, puis triées automatiquement.
- **Ouvrir un dossier** — un dossier de rushs déjà sur le PC, sans copie.
- **Projets récents** — un clic pour reprendre un voyage.

Fermer la fenêtre arrête RushCut. Rien ne sort de la machine.
Lancement manuel : `engine\.venv\Scripts\pythonw.exe -m rushcut.cli fenetre`.

## Un reel Instagram en une commande

```powershell
python reel.py rushes/lisbonne --music musique.mp3 --style moody --duree 20 --titre "Lisbonne"
python reel.py rushes/lisbonne --music musique.mp3 --style all          # les 4 styles pour comparer
python reel.py rushes/lisbonne --style golden --dry-run                 # planche contact + plan, sans vidéo
```

Résultat dans `exports/` :

- `lisbonne_moody_2026-05-02.mp4` — 1080×1920, H.264 High, CRF 18, 30 i/s
  (25 si les rushs sont en 25/50p), AAC 320k, faststart, balisé BT.709 ;
- `…_planche.jpg` — un plan par vignette, numéroté, avec son timecode,
  cadré et étalonné exactement comme dans la vidéo ;
- `….json` — le plan de montage, pour retoucher sans tout recalculer :

```powershell
python reel.py remplacer exports/lisbonne_moody_2026-05-02.json 3   # remplace le plan 3
python reel.py rendu exports/lisbonne_moody_2026-05-02.json         # refait la vidéo après retouche
```

Ce que fait la commande, dans l'ordre :

1. **Tri** incrémental du dossier (flou, tremblé, mal exposé, doublons écartés).
2. **Musique** : tempo, temps forts et montée (refrain/drop) ; le reel démarre
   juste avant la montée. Sans musique : tempo virtuel et export muet.
3. **Montage** : coupes sur les temps (1, 2 ou 4 temps par plan selon le
   style), plan d'ouverture accrocheur, plan de fin calme, jamais deux plans du
   même rush à la suite, vrais ralentis uniquement sur les rushs 50/60/120p,
   zoom lent (Ken Burns) ou zoom sec sur les temps forts.
4. **Cadrage 9:16 intelligent** : visages, saillance et mouvement propre du
   sujet (le mouvement de caméra est compensé), panoramique doux si le sujet
   se déplace.
5. **Couleur**, plan par plan, en une seule LUT 3D 10 bits : profil détecté
   (D-Log, D-Log M, HLG/PQ ou normal) → **LUT officielle DJI** de la caméra →
   équilibrage exposition / balance des blancs entre plans et caméras → look
   du style.
6. **Finitions** : halo, vignette, grain, letterbox, titre de lieu en
   capitales espacées (Garamond), fondu au noir. Un seul encodage.

### Styles

| Style | Rythme | Couleur | Finitions |
|---|---|---|---|
| `moody` | 2–4 temps/plan | désaturé, noirs relevés, froid | letterbox 2.39, grain, vignette |
| `golden` | 2–4 temps, fondus, ralentis | chaud, hautes lumières douces | halo (bloom) |
| `kodak` | 2 temps | argentique chaud, ombres vertes | grain marqué |
| `blockbuster` | 1–2 temps, zooms secs | teal & orange, contraste fort | — |

Les styles sont des fichiers YAML dans `presets/` : dupliquez-en un pour créer
le vôtre (`python reel.py styles` les liste). Vos **presets Lightroom** (.xmp)
se convertissent en styles vidéo :

```powershell
python reel.py presets importer "C:\chemin\vers\mes\presets"
python reel.py rushes/lisbonne --style lr-golden-hour
```

Les styles importés restent dans `presets/importes/`, ignoré par git.

### Première installation

```powershell
winget install Gyan.FFmpeg                       # macOS : brew install ffmpeg
cd engine
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
cd ..
python reel.py installer      # LUTs officielles DJI + modèle de détection de visages
python reel.py demo-test      # faux rushs (mires + bips) pour vérifier la chaîne
```

### Avec Claude Code

Le fichier `CLAUDE.md` décrit l'outil à Claude Code : on peut lui demander
« monte rushes/lisbonne en style moody, 20 secondes », « refais avec des plans
plus calmes » ou « remplace le plan 3 ». La commande `/reel <dossier> [style]
[durée] [titre]` fait la même chose.

## État du projet

| Phase | Contenu | État |
|---|---|---|
| 0 | Maquette des 4 écrans (`reference/`) | faite |
| 1 | Moteur de tri Python — indexation, découpage en plans, mesures, scores, doublons, proxys | **faite, testée** |
| 2 | Application locale — serveur FastAPI + interface React : Bibliothèque, Tri auto, Revue | **faite, testée** |
| 3 | Montage automatique — réalisateur local + Claude, rendu FFmpeg 9:16 | **faite, testée** |
| 4 | Reel ciné — profils couleur par caméra, LUTs DJI, looks YAML, presets Lightroom, cadrage intelligent, beat, planche contact, retouches JSON | **faite, testée** |
| 5 | Tags IA (CLIP sur GPU), recherche par contenu, montage narratif | à faire |

```
capclaude/
  reel.py     point d'entrée court (python reel.py …)
  presets/    styles YAML (moody, golden, kodak, blockbuster…)
  engine/     moteur : tri, couleur, cadrage, montage, rendu, serveur local
  ui/         interface (React + Vite)
  reference/  la maquette d'origine
  docs/       architecture
```

## Choix d'architecture

**Rendu : FFmpeg comme chaîne image, composition React par-dessus.**
La priorité est la qualité d'image. Un rendu passant par un navigateur
(Remotion) est limité au 8 bits sRGB, ce qui est rédhibitoire pour du D-Log et
pour un étalonnage propre. FFmpeg permet de rester en 10 bits, d'appliquer les
LUT en espace linéaire et d'exporter sans génération de perte. Les titres
animés et les transitions complexes sont rendus séparément en PNG avec canal
alpha, puis **composités par-dessus** l'image : liberté créative côté React,
sans dégrader un pixel des rushs.

**Forme : serveur Python local + front React, empaqueté en Tauri à la fin.**
L'état vit dans SQLite, le traitement est incrémental et reprenable après
interruption, et aucune décision humaine n'est jamais écrasée par une
réanalyse.

Détails dans [`docs/architecture.md`](docs/architecture.md).

## Installation

Prérequis : Python 3.11+, FFmpeg, et un GPU NVIDIA (facultatif, mais les proxys
et l'export sont nettement plus rapides avec NVENC).

```powershell
winget install Gyan.FFmpeg

cd engine
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Si FFmpeg n'est pas dans le `PATH`, le moteur le retrouve seul dans les
emplacements d'installation habituels (WinGet, Scoop, Chocolatey,
`C:\ffmpeg\bin`). Sinon, pointez-le avec la variable d'environnement
`RUSHCUT_FFMPEG` vers le dossier `bin`.

## L'application

```powershell
rushcut app "D:\Rushs\Maroc"
```

Le navigateur s'ouvre sur l'interface. Trois écrans, repris de la maquette :

- **Bibliothèque** — grille des rushs avec vignettes, filtres par jour, source et
  statut, lecteur vidéo, et la timeline des plans détectés avec les segments
  retenus. Raccourcis `G` / `X` pour garder ou rejeter, `1`–`5` pour noter,
  flèches pour passer au rush suivant.
- **1 · Tri auto** — les trois étapes du tri avec leurs réglages, et le bouton
  qui lance tout. La progression s'affiche en haut pendant le traitement.
- **2 · Revue** — chaque décision du moteur avec sa vignette, son score, sa
  raison, et le détail de ses cinq mesures. Tout se retourne en un clic.
- **3 · Montage auto** — durée, format, style, musique et consigne ; trois
  variantes produites instantanément (c'est du texte), leur liste de montage
  détaillée, puis l'export MP4 de celle qu'on garde.

Rien ne sort de la machine : le serveur n'écoute que sur `127.0.0.1`.

Les proxys de lecture sont créés au premier clic sur un rush — inutile
d'attendre que les 512 soient encodés avant de pouvoir regarder quoi que ce
soit. L'écran de tri permet de tous les générer d'avance si vous préférez.

### Modifier l'interface

```powershell
cd ui
npm install
npm run dev      # rechargement à chaud, l'API reste servie par `rushcut app`
npm run build    # régénère ui/dist, que `rushcut app` sert
```

## Ligne de commande

Le moteur se pilote aussi sans interface — c'est ce qui sert à juger la qualité
du tri et à régler les seuils.

```powershell
# Tout enchaîner : index, analyse, doublons, proxys
rushcut tri "D:\Rushs\Maroc"

# Index seul — aucune image décodée, quelques secondes sur 150 fichiers
rushcut index "D:\Rushs\Maroc"

# Voir les décisions, comme l'écran de revue de la maquette
rushcut revue "D:\Rushs\Maroc"
rushcut revue "D:\Rushs\Maroc" --verdict reject

# Découper les segments retenus en petits MP4, pour juger le tri à l'œil.
# C'est le seul vrai test : les chiffres ne disent pas si le plan est beau.
rushcut apercu "D:\Rushs\Maroc"

# Détail d'un rush : ses plans, leurs mesures, l'explication du verdict
rushcut plan "D:\Rushs\Maroc" 12

# Exporter les segments retenus — l'entrée du montage automatique
rushcut export "D:\Rushs\Maroc"
```

Options utiles :

| Option | Effet |
|---|---|
| `--severite souple\|equilibre\|strict` | niveau du nettoyage |
| `--limite 10` | n'analyser que 10 rushs, pour juger le réglage avant de lancer le lot |
| `--sans-proxy` | sauter l'étape la plus lente |
| `--force` | réanalyser même ce qui est déjà traité |
| `--hwaccel cuda` | décodage GPU |

Tout vit dans `<dossier>/.rushcut/` : base SQLite, proxys, vignettes. Supprimer
ce dossier remet le projet à zéro sans toucher aux rushs.

## Ce que le moteur mesure

Un seul passage de décodage par fichier, en 480×270 à 8 images par seconde,
produit tout :

- **Découpage en plans** — un rush de 2 minutes contient souvent 5 ou 6 plans
  distincts. Le seuil est adaptatif : un rush agité ne se fait pas découper en
  confettis.
- **Netteté** — variance du laplacien, pour repérer les pertes de mise au point.
- **Mouvement** et **tremblement**, mesurés séparément. Le mouvement est le
  déplacement médian ; le tremblement est la secousse de ce déplacement. Les
  confondre ferait rejeter tous les beaux mouvements de drone.
- **Exposition** — pixels brûlés, pixels bouchés, luminance moyenne.
- **Composition** — répartition des contours et richesse de couleur. C'est un
  indicateur grossier, pas un jugement esthétique.
- **Empreinte perceptuelle** par plan, pour grouper les reprises d'un même plan.
- **Profil log** — DJI n'inscrit pas « D-Log » dans le fichier ; l'histogramme
  le trahit (noirs levés, contraste plat, saturation basse), et les seuils
  d'exposition s'ajustent en conséquence.

Les plans 50p sont repérés et gardés en entier : c'est la matière du ralenti.

## Tests

```powershell
cd engine
.\.venv\Scripts\python.exe -m pytest -q
```

Les tests marqués `ffmpeg` fabriquent de vraies petites vidéos (nette, floue,
noire, 50p) et font tourner le pipeline complet : c'est ce qui vérifie que les
mesures d'image se comportent comme prévu, et pas seulement la plomberie.

## Calage des seuils

La marche à suivre sur un nouveau dossier :

```powershell
rushcut tri "D:\Rushs\Maroc" --limite 15 --sans-proxy
rushcut revue "D:\Rushs\Maroc"
rushcut apercu "D:\Rushs\Maroc"     # puis regarder les extraits
```

Si le tri rejette de bons plans, passez en `--severite souple` ; s'il garde
trop, en `strict`. Les trois niveaux sont définis dans
`engine/rushcut/config.py`.

## Le montage automatique

Deux réalisateurs derrière la même interface :

- **Local**, par défaut : hors ligne, gratuit, reproductible. Il ouvre sur le
  meilleur plan, n'enchaîne jamais deux plans du même fichier, alterne les
  énergies, ralentit les plans 50p et cale les coupes sur les temps forts de
  la musique. Il ne sait pas ce que les plans *montrent* — ça viendra avec les
  tags (phase 4).
- **Claude**, si `ANTHROPIC_API_KEY` est définie et que le paquet `anthropic`
  est installé : la consigne en français est alors suivie. Seule la fiche
  texte des segments est envoyée, jamais la vidéo — quelques centimes par
  montage. Si l'appel échoue, le montage local prend le relais : vous n'êtes
  jamais bloqué sans résultat.

Le rendu passe par **un seul encodage FFmpeg**. Découpe, ralentis, étalonnage,
recadrage, transitions et titres vivent dans un unique `filter_complex` :
aucun fichier intermédiaire, donc aucune génération de compression perdue.

### Étalonnage des rushs log

Les rushs détectés en log sont ramenés en Rec.709 par un LUT 3D. Deux cas :

- vous déposez un `.cube` dans `<projet>/.rushcut/luts/` → il est utilisé tel
  quel. **C'est la bonne solution**, le LUT officiel du fabricant étant
  toujours plus juste ;
- sinon RushCut en génère un à partir de la courbe D-Log publiée par DJI, avec
  compression progressive des hautes lumières plutôt qu'un écrêtage. C'est une
  approximation honnête, pas le LUT constructeur.

### Musique

Déposez un MP3 dans le dossier des rushs ou dans `.rushcut/musique/`. Le tempo
et les temps forts sont détectés (flux spectral + autocorrélation, sans
dépendance lourde) et les coupes s'y calent.

## À propos de l'accélération GPU

L'encodeur est choisi à l'exécution, pas d'après la liste `ffmpeg -encoders` :
un FFmpeg récent annonce `h264_nvenc` même quand le pilote NVIDIA installé est
trop ancien pour l'API nvenc attendue, et l'échec n'apparaîtrait qu'au premier
encodage. Le moteur encode donc une image de test au démarrage et retient le
premier encodeur qui marche vraiment — NVENC, puis QuickSync, puis x264.

La ligne affichée au lancement dit lequel a été retenu, et pourquoi quand il
retombe sur le CPU.
