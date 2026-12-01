# RushCut — mémo pour Claude Code

Outil **local** de montage automatique de reels Instagram voyage (9:16, calés
sur la musique, étalonnés ciné). L'utilisateur filme en **DJI Osmo Pocket 4**
(D-Log ou normal), **drones DJI** (D-Log M ou normal) et **smartphone**.
Tout se fait en **français** : réponses, commentaires, messages de commit.

## Lancer un reel

Toujours via le Python du moteur (rien à activer) :

```powershell
python reel.py <dossier> --music <fichier> --style <style> --duree <s> --titre "<Lieu>"
```

| Option | Effet |
|---|---|
| `--style` | `moody` · `golden` · `kodak` · `blockbuster` · `all` (les 4) · ou tout preset de `presets/` (ex. `lr-autumn-mood`) |
| `--duree` | 7 à 60 s (défaut 15) |
| `--titre` | titre de lieu élégant ; sans titre, pas de texte |
| `--music` | sans musique : tempo virtuel, export **sans son** |
| `--dry-run` | planche contact + plan JSON seulement (rapide) |
| `--best` | encodage x264 `slow` (plus long, plus fin) |
| `--calme` / `--energique` | privilégier les plans posés / qui bougent |
| `--letterbox 0` ou `2.39` | forcer ou retirer les bandes cinéma |
| `--sans-zoom` | pas de Ken Burns ni de zoom sec |
| `--graine N` | autre arbitrage à qualité égale (variante) |
| `--sortie` | dossier des exports (défaut `exports/`) |

Sorties dans `exports/` : `lieu_style_date.mp4`, `lieu_style_date.json`
(plan de montage), `lieu_style_date_planche.jpg` (planche contact numérotée).

## Répondre aux demandes en langage naturel

- **« monte rushes/lisbonne en style moody, 20 secondes »** →
  `python reel.py rushes/lisbonne --style moody --duree 20 --titre "Lisbonne"`.
  Cherche une musique dans le dossier ou demande laquelle si plusieurs ; s'il
  n'y en a pas, préviens que l'export sera muet. Donne ensuite le chemin de la
  vidéo et de la planche, et **regarde la planche (outil Read sur le .jpg)**
  pour commenter le choix des plans.
- **« compare les styles »** → `--style all`.
- **« refais avec des plans plus calmes »** → même commande + `--calme`
  (ou `--energique` pour l'inverse). « une autre version » → `--graine 1`, 2…
- **« remplace le plan 3 »** → `python reel.py remplacer <plan.json> 3`
  (prend la meilleure alternative d'un autre rush, même durée, puis refait la
  vidéo). Pour un plan précis : lire `alternatives` dans le JSON et passer
  `--segment <id>`.
- **Retouche fine** (« le plan 2 plus long », « plus de grain », « pas de
  titre », « plan 4 recadré à gauche ») → **éditer le plan JSON** puis
  `python reel.py rendu <plan.json>` : aucun recalcul d'analyse.
  - `montage.clips[i]` : `start_s`/`end_s` (secondes dans le rush source),
    `speed` (0.5 = ralenti, uniquement si `src_fps` ≥ 48), `zoom0`/`zoom1`,
    `punch`, `framing.cx0`/`cx1` (centre horizontal 0–1 du cadre 9:16),
    `transition` (`cut`/`fade`/`fadeblack`) et `transition_s`.
  - Garder la durée totale : si un plan s'allonge, raccourcir un voisin.
    Une coupe doit tomber sur un temps : durée d'un plan = n × 60/BPM
    (BPM dans `musique.bpm`).
  - `montage.look` : clés couleur (voir ci-dessous). `montage.finish` :
    `letterbox`, `grain`, `vignette`, `halo`, `fondu_noir_s`.
  - `montage.titles` : `[{"text": "Lisbonne", "subtitle": "", "at_s": 0.6, "duration_s": 2.6}]`.
- **« crée un style »** → dupliquer un YAML de `presets/` et l'ajuster.
- **« utilise mes presets Lightroom »** →
  `python reel.py presets importer "<dossier .xmp>"` puis `--style lr-<nom>`.
  Ce sont des presets **achetés** : ne jamais les copier dans le dépôt
  (`presets/importes/` et `*.xmp` sont ignorés par git).

## Presets (`presets/*.yaml`)

```yaml
rythme:   beats_par_plan [min,max], plan_min_s/plan_max_s (sans musique),
          transition, transition_s, part_ralentis, ken_burns, zoom_punch
couleur:  exposition, contraste, pivot, noirs, blancs, roll_off, saturation,
          vibrance, temperature, teinte, ombres/tons_moyens/hautes_lumieres
          {teinte°, force}, hsl {rouge…magenta: {teinte, saturation, luminance}},
          courbe / courbe_r / courbe_v / courbe_b [[x,y]…], teal_orange,
          melange, lut (chemin .cube créatif)
finitions: letterbox, grain, vignette, halo, fondu_noir_s
```
`python reel.py styles` liste tout. Un YAML modifié est pris en compte
immédiatement.

## Couleur : comment c'est fait (à respecter)

1. **Détection du profil par rush** (`rushcut/color`) : les DJI déclarent
   `bt709` même en D-Log → la détection combine 10 bits, modèle de caméra et
   histogramme (noirs relevés, contraste plat, **plafond des hautes lumières
   ≈ 215/255** en D-Log). HLG/PQ (iPhone) via les métadonnées. Le choix manuel
   (`user_color_profile`) n'est jamais écrasé.
2. **Normalisation** vers Rec.709 : LUT **officielle DJI** du modèle
   (`engine/luts/dji/`, téléchargées par `python reel.py installer`), sinon
   formule D-Log du whitepaper ; HLG/PQ par tone-mapping doux.
3. **Équilibrage** plan par plan (exposition, balance des blancs) pour que les
   caméras se raccordent — en épargnant les couchers de soleil.
4. **Look** du style, puis **une seule LUT 3D par plan** (`lut3d`, tétraédrique,
   10 bits), puis finitions et **un seul encodage**.

## Architecture

- `engine/rushcut/` : `probe`, `analyze`, `score`, `pipeline` (tri) ;
  `reframe.py` (cadrage 9:16 : visages, saillance, mouvement) ;
  `color/` (profils, LUTs, looks, XMP) ; `montage/` (`presets`, `director`,
  `music`, `prepare`, `render`, `contact`, `reel`, `service`) ;
  `server.py` + `ui/` (application locale).
- Données d'un projet : `<dossier>/.rushcut/` (SQLite, cache des cadrages,
  équilibrages et LUTs). Le supprimer remet le projet à zéro sans toucher aux rushs.
- Tests : `cd engine; .venv\Scripts\python.exe -m pytest -q`.
  `python reel.py demo-test` fabrique des rushs synthétiques (mires + bips).

## Règles

- Ne jamais supprimer ni modifier un rush. Ne jamais committer de rushs,
  musiques, exports, LUTs DJI ou presets achetés.
- Livrer des fichiers complets ; tester chaque étape (tests + vrai rendu) ;
  regarder les images produites avant d'affirmer que « c'est beau ».
- Après chaque étape, proposer la commande git (`git add` / `commit` / `push`).
