"""Science couleur de RushCut.

Chaine d'un plan, de gauche a droite :

    fichier (code) ──► transformation d'entree ──► correction de plan ──► look ──► Rec.709
                       (D-Log, D-Log M, HLG,       (exposition, balance   (reglages
                        PQ, Rec.709 → affichable)   des blancs, mesurees)  creatifs)

Le tout est cuit en une seule LUT 3D par plan (`bake_clip_lut`), que le rendu
passe a FFmpeg (`lut3d=file=...:interp=tetrahedral`).

Modules :
  * transfer  — courbes (D-Log, HLG, PQ, BT.709), gamuts, rendu filmique ;
  * cube      — E/S .cube et interpolation (identique a FFmpeg) ;
  * official  — LUT officielles DJI : choix par modele, telechargement ;
  * inputs    — transformation d'entree par profil ;
  * profiles  — detection du profil d'un rush ;
  * balance   — mesure et application de la correction de plan ;
  * look      — reglages creatifs ;
  * xmp       — conversion d'un preset Lightroom en look ;
  * bake      — composition et cuisson de la LUT de plan.
"""

from .bake import bake_clip_lut, clip_transform
from .balance import Balance, measure_balance, solve_balance
from .cube import Cube, apply_cube, read_cube, write_cube
from .inputs import PROFILES, build_input, input_transform
from .look import Look
from .official import DEFAULT_LUTS_DIR, download_official_luts, find_official_lut
from .profiles import ProfileGuess, detect_profile, effective_profile
from .xmp import look_from_xmp

__all__ = [
    "PROFILES",
    "ProfileGuess",
    "detect_profile",
    "effective_profile",
    "Look",
    "look_from_xmp",
    "Balance",
    "measure_balance",
    "solve_balance",
    "bake_clip_lut",
    "clip_transform",
    "Cube",
    "read_cube",
    "write_cube",
    "apply_cube",
    "input_transform",
    "build_input",
    "download_official_luts",
    "find_official_lut",
    "DEFAULT_LUTS_DIR",
]
