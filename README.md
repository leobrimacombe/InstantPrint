# InstantPrint 🛠️

Application de bureau (Windows) pour rendre un modèle 3D **imprimable**.
Tu déposes ton fichier, tu choisis une méthode de réparation, ça tourne tout seul,
et tu récupères un `.stl` prêt pour le slicer.

Pensé pour les modèles cassés : **assets rippés de jeu**, trous, normales inversées,
géométrie non-manifold, surfaces ouvertes.

![stack](https://img.shields.io/badge/stack-FastAPI%20%2B%20trimesh%20%2B%20pymeshlab-ff5e1a)

---

## 🚀 Lancement

InstantPrint est une **application de bureau** : une fenêtre native, pas un site.

### Utilisateur final
Installe via **`InstantPrint-Setup.exe`** (voir [PACKAGING.md](PACKAGING.md)), puis
lance InstantPrint depuis le menu Démarrer.

### Développement (lancer depuis le code source)
Double-clique sur **`run.bat`** (ou en terminal : `run.bat`).
Ça crée le venv, installe les dépendances et ouvre directement la fenêtre de l'app.

> La 1ʳᵉ fois ça prend 1-2 min (téléchargement de pymeshlab notamment).

Pour construire l'exe distribuable, voir **`build.bat`** et [PACKAGING.md](PACKAGING.md).

---

## ⭐ Méthode recommandée : Miniature

Pour imprimer une **miniature à partir d'un modèle de jeu** (Star Citizen, etc.) :

1. Dépose le fichier (`.ctm` des rips acceptés directement).
2. Choisis **Miniature — impression fidèle**, règle la **taille finale** (mm) et la **précision**.
3. Le `.stl` sort à la bonne taille, étanche, en un seul solide : il va direct dans le slicer.

Ce qu'elle fait :
- **Vitres → murs** : l'intérieur (cockpit…) est rempli, la verrière devient une paroi.
- **Surface posée exactement sur l'original** (champ de distance exact) : pas d'effet voxel/escalier, pas de lissage qui fait fondre les détails.
- **Arêtes vives** reconstruites (sommets placés à l'intersection des plans d'origine).
- **Parties sans épaisseur** (antennes, ailerons en feuille) épaissies à l'épaisseur mini imprimable.
- **Allègement sans perte** (erreur max 0,01 mm) avec solide garanti (manifold3d).

| Réglage | Résine | FDM (buse 0,4) |
|---|---|---|
| Précision | 0,05 – 0,1 mm | 0,15 – 0,2 mm |
| Épaisseur mini | 0,3 – 0,4 mm | 0,8 mm |

> La précision est plafonnée automatiquement selon la mémoire (~300 M cellules) :
> sur un gros modèle très fin, elle peut être légèrement relevée.

## 🧪 Autres méthodes

| Méthode | Garde les détails ? | Étanche garanti ? | Quand l'utiliser |
|---|---|---|---|
| **Nettoyage fidèle (MeshLab)** | ✅ géométrie d'origine | ❌ | Modèle presque bon : soude, bouche les trous. |
| **Coquille / Coquille HD** | ⚠️ | ✅ | Ancienne approche « enveloppe » (voxel / Alpha Wrap). |
| **Ultra / Voxel** | ⚠️ selon résolution | ✅ | Remesh volumique générique. |
| **Poisson** | arrondit les arêtes | ✅ | Formes organiques. |
| **Convex Hull** | ❌ | ✅ | Dernier recours / socle / test. |

---

## 🩺 Dépannage

- **`libGL.so.1` introuvable (Linux)** : `sudo apt install libgl1 libopengl0`
- **pymeshlab refuse de s'installer** : il faut Python 3.9–3.12 (pas 3.13 pour l'instant).
- **Le modèle ne se charge pas** : vérifie le format (STL/CTM/OBJ/PLY/GLB/GLTF/OFF/3MF).

---

## 🗂️ Structure

```
instantprint/
├── desktop.py         # lanceur de l'app : fenêtre native + serveur interne
├── backend/
│   ├── main.py        # API interne (upload / repair / download / update)
│   ├── repair.py      # les méthodes de réparation
│   ├── miniature.py   # méthode Miniature (modèle de jeu -> impression)
│   ├── ctm.py         # lecteur OpenCTM (.ctm) en Python pur
│   ├── updater.py     # mises à jour auto via GitHub Releases
│   └── version.py     # numéro de version (source unique)
├── frontend/
│   └── index.html     # interface (HTML/CSS/JS, pas de build)
├── instantprint.spec  # recette PyInstaller (.exe)
├── installer/         # recette Inno Setup (setup.exe) + icône
├── requirements.txt
├── run.bat            # lancer l'app en dev
└── build.bat          # construire l'exe + l'installeur
```

L'interface est du HTML servi **en local** par un serveur interne à l'app —
l'utilisateur ne voit qu'une fenêtre. Aucune donnée n'est envoyée sur internet
(seule la vérification de mise à jour interroge GitHub).
