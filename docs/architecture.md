# Architecture

## Vue d'ensemble

```
   dossier de rushs (D:\Rushs\Maroc)
            │
            ▼
   ┌─────────────────────────────┐
   │ MOTEUR DE TRI (Python)      │   phase 1 — faite
   │  index → analyse → doublons │
   │  → proxys → segments.json   │
   └─────────────────────────────┘
            │  SQLite : <dossier>/.rushcut/index.db
            ▼
   ┌─────────────────────────────┐
   │ API locale (FastAPI)        │   phase 3 — faite
   │  rushcut/server.py          │
   └─────────────────────────────┘
            │  HTTP sur 127.0.0.1 uniquement
            ▼
   ┌─────────────────────────────┐
   │ INTERFACE (React + Vite)    │   phase 3 — faite
   │  ui/ — écrans de la maquette│   (Tauri plus tard)
   └─────────────────────────────┘
            │  liste de montage
            ▼
   ┌─────────────────────────────┐
   │ RÉALISATEUR                 │   phase 3 — faite
   │  local (règles) ou Claude   │
   │  texte seul, jamais de vidéo│
   └─────────────────────────────┘
            │  liste de montage (Edl)
            ▼
   ┌─────────────────────────────┐
   │ RENDU FFmpeg                │   phase 3 — faite
   │  un seul encodage, 1080×1920│
   └─────────────────────────────┘
```

## Pourquoi ce découpage

**Le moteur ne dépend de rien.** Il se pilote en ligne de commande et écrit
dans une base SQLite posée à côté des rushs. L'interface, l'API et le rendu
viennent se brancher dessus ; aucun d'eux n'est nécessaire pour trier.
Conséquence pratique : on peut juger la qualité du tri sur de vrais rushs avant
d'écrire une ligne d'interface.

**Un seul passage de décodage.** Décoder de la 4K est le coût dominant. Les
mesures — coupes, netteté, mouvement, tremblement, exposition, empreinte — sont
toutes calculées dans la même boucle, sur un flux 480×270 à 8 i/s. Un deuxième
passage pour une deuxième mesure doublerait le temps de traitement d'un lot de
200 Go.

**Les proxys sont facultatifs.** Ils ne servent qu'à la fluidité de la revue.
L'export final repart toujours du fichier source, donc leur compression
n'affecte jamais la qualité livrée. C'est aussi l'étape la plus lente, d'où
`--sans-proxy` pour un premier essai.

## Robustesse

Trois garanties, chacune couverte par un test :

1. **Reprise après interruption.** Chaque rush porte un statut
   (`pending` / `analyzed` / `error`). Relancer l'analyse saute ce qui est déjà
   fait. La base est en WAL, donc une coupure de courant ne la corrompt pas.

2. **Identité stable des fichiers.** Un rush est identifié par un `content_key`
   = taille + date + empreinte des premiers et derniers 256 Kio. Renommer ou
   déplacer un dossier ne déclenche pas de réanalyse ; réécrire un fichier, si.
   On ne lit jamais 4 Go pour calculer un hash.

3. **Les décisions humaines ne sont jamais écrasées.** Les colonnes `verdict`
   (moteur) et `user_verdict` (vous) sont distinctes. Une réanalyse met à jour
   les mesures et le verdict automatique, et réapplique votre choix par numéro
   de plan — sauf si les bornes du plan ont bougé de plus de 0,25 s, auquel cas
   le choix portait sur une autre image et n'est pas reporté.

Par ailleurs, un fichier illisible met un rush en `error` avec son message,
sans interrompre le lot. Et si NVENC refuse un flux (10 bits, résolution
exotique), la génération de proxy retombe sur x264 plutôt que de laisser le
rush sans proxy.

## Modules du moteur

| Fichier | Rôle |
|---|---|
| `config.py` | réglages, niveaux de sévérité, pondération du score, emplacements |
| `db.py` | schéma SQLite et accès ; garanties d'idempotence |
| `ffmpeg.py` | localisation des binaires, choix de l'encodeur, flux d'images brutes |
| `probe.py` | métadonnées : caméra, jour de tournage, 50p, profondeur, rotation |
| `analyze.py` | passage de décodage unique : coupes + mesures + empreintes |
| `score.py` | score composite, verdict, et les deux niveaux d'explication |
| `dedupe.py` | regroupement des reprises d'un même plan |
| `pipeline.py` | orchestration des quatre étapes, export JSON |
| `montage/models.py` | la liste de montage : contrat entre réalisateur et rendu |
| `montage/director.py` | réalisateur local (règles) et réalisateur Claude |
| `montage/music.py` | tempo et temps forts, sans dépendance lourde |
| `montage/lut.py` | conversion log → Rec.709 |
| `montage/render.py` | construction du filter_complex et encodage |
| `montage/service.py` | pont entre la base et le montage |
| `cli.py` | commandes `tri`, `revue`, `plan`, `apercu`, `export`, `app`… |
| `server.py` | API locale lue par l'interface : mêmes données que la CLI |

## Le contrat entre les phases

`rushcut export` produit `.rushcut/segments.json`. C'est **le** point de
jonction : la phase 4 n'a besoin de rien d'autre.

```json
{
  "segments": [
    {
      "fichier": "DJI_20251012_0931.MP4",
      "plan": 1,
      "debut_s": 0.625,
      "fin_s": 5.0,
      "duree_s": 4.375,
      "score": 72.5,
      "source": "DRONE",
      "fps": 25.0,
      "ralenti_possible": false,
      "jour": "J1",
      "tourne_le": "2025-10-12T09:31:00",
      "profil": "log",
      "resolution": "3840x2160",
      "raison": "très stable, belle lumière",
      "mesures": { "nettete": 64.3, "stabilite": 86.2, "exposition": 87.8,
                   "composition": 89.2, "mouvement": 81.5 }
    }
  ]
}
```

Ce fichier ne contient que du texte. C'est lui que le réalisateur IA reçoit,
avec votre consigne — jamais la vidéo. Quelques centimes par montage.

## Limites assumées

- **Les seuils demandent un calage sur chaque style de tournage.** Ils ont été
  vérifiés sur des rushs synthétiques puis sur 512 fichiers réels (Osmo Pocket 4,
  4K HEVC 10 bits, D-Log), mais un style différent peut les prendre en défaut.
- **Le « mouvement » mesure le déplacement dominant de l'image**, pas celui de
  la caméra. Sur un plan fixe avec un sujet très mobile, les deux se
  confondent. Acceptable pour un tri, à garder en tête.
- **La « composition » est un indicateur grossier** : répartition des contours
  et richesse de couleur. Elle écarte les images plates, elle ne juge pas un
  cadrage.
- **Les tags de contenu n'existent pas encore** (phase 4). Sans eux, le
  réalisateur sait qu'un plan est beau, pas qu'il montre des dunes. La
  consigne en français n'est donc suivie que par le réalisateur Claude.
- **Le recadrage 9:16 garde le centre de l'image.** Il n'y a pas de suivi de
  sujet : un sujet décentré peut sortir du cadre.
- **Le LUT généré est une approximation**, pas le LUT constructeur.

## Encodeurs : vérifier plutôt que croire

`ffmpeg -encoders` liste ce qui est compilé dans le binaire, pas ce qui
fonctionne sur la machine. Cas rencontré en vrai : FFmpeg 9 annonce
`h264_nvenc` sur une RTX 5070, mais le pilote NVIDIA 581.83 expose l'API nvenc
13.0 alors que FFmpeg en exige 13.1 — l'échec n'apparaît qu'au premier
encodage réel.

Le moteur encode donc une image de test par encodeur candidat, une fois par
session, et retient le premier qui aboutit. Sans ça, un lot de 500 proxys
échouerait fichier par fichier avec repli CPU à chaque fois, soit deux
invocations FFmpeg par rush au lieu d'une.
