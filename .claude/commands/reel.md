---
description: Monte un reel Instagram voyage — /reel <dossier> [style] [durée] [titre]
argument-hint: <dossier> [moody|golden|kodak|blockbuster|all] [durée en s] [titre]
allowed-tools: Bash(python reel.py:*), Read, Glob
---

Monte un reel avec RushCut à partir de : `$ARGUMENTS`

Interprète les arguments dans cet ordre : dossier de rushs (obligatoire),
style (défaut `moody`), durée en secondes (défaut 15, entre 7 et 60), puis
titre de lieu (défaut : aucun ; si l'utilisateur donne un lieu, l'utiliser).
Tout argument peut être formulé librement (« golden 20s Lisbonne »).

Étapes :

1. Vérifie que le dossier existe. Cherche une musique (`*.mp3`, `*.wav`,
   `*.m4a`, `*.aac`, `*.flac`) dans le dossier et dans `musique/` ; s'il y en
   a plusieurs, prends celle dont le nom évoque le lieu ou demande ; s'il n'y en
   a aucune, préviens que le reel sera muet (tempo virtuel).
2. Lance :
   `python reel.py "<dossier>" --music "<musique>" --style <style> --duree <durée> --titre "<titre>"`
   (sans `--music` s'il n'y en a pas, sans `--titre` si aucun titre).
3. Lis la planche contact produite (`exports/*_planche.jpg`) avec l'outil Read
   et commente brièvement : accroche du plan 1, variété, plan de fin, qualité
   de l'étalonnage. Signale les avertissements affichés par la commande.
4. Réponds en français avec : chemin de la vidéo, de la planche, du plan JSON,
   et propose les retouches possibles (« remplace le plan N », « plus calme »,
   « autre style », « --best pour l'export final »).
