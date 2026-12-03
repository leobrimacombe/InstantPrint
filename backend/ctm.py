"""
Lecteur OpenCTM (.ctm) en Python pur — format courant des exports de
modèles de jeu (ex. Star Citizen). Gère les 3 méthodes : RAW, MG1, MG2.

Seule la géométrie (sommets + triangles) est lue : normales, UV et attributs
sont ignorés (inutiles pour l'impression). Aucune dépendance externe : la
décompression LZMA utilise le module standard `lzma`.

Spécification : http://openctm.sourceforge.net/media/FormatSpecification.pdf
"""
import lzma
import struct

import numpy as np


class _Reader:
    def __init__(self, data: bytes):
        self.d = data
        self.o = 0

    def raw(self, n: int) -> bytes:
        if self.o + n > len(self.d):
            raise ValueError("Fichier CTM tronqué")
        b = self.d[self.o:self.o + n]
        self.o += n
        return b

    def i32(self) -> int:
        return struct.unpack("<i", self.raw(4))[0]

    def f32(self) -> float:
        return struct.unpack("<f", self.raw(4))[0]

    def tag(self, expected: str) -> None:
        t = self.raw(4)
        if t != expected.encode():
            raise ValueError(f"CTM invalide : section {expected} attendue, {t!r} trouvée")

    def string(self) -> str:
        n = self.i32()
        return self.raw(n).decode("utf-8", "replace") if n > 0 else ""

    def lzma_block(self, out_size: int) -> np.ndarray:
        """Bloc compressé : taille (int32) + 5 octets de propriétés LZMA + flux.
        On reconstruit un en-tête .lzma « alone » pour le module standard."""
        packed = self.i32()
        props = self.raw(5)
        stream = self.raw(packed)
        data = lzma.decompress(props + struct.pack("<Q", out_size) + stream,
                               format=lzma.FORMAT_ALONE)
        return np.frombuffer(data[:out_size], dtype=np.uint8)

    def packed_ints(self, count: int, size: int, signed: bool) -> np.ndarray:
        """Entiers 32 bits stockés en « plans d'octets » (MSB d'abord,
        composante par composante) pour mieux compresser."""
        b = self.lzma_block(count * size * 4).reshape(4, size, count)
        b = b.astype(np.uint32)
        v = (b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]   # (size, count)
        v = v.T.copy()                                          # (count, size)
        if signed:
            s = v.astype(np.int64)
            v = np.where(s & 1, -((s + 1) >> 1), s >> 1)
        return v

    def packed_floats(self, count: int, size: int) -> np.ndarray:
        v = self.packed_ints(count, size, signed=False)
        return v.astype(np.uint32).view(np.float32)


def _restore_indices(idx: np.ndarray) -> np.ndarray:
    """Inverse du codage différentiel des indices (MG1/MG2), arithmétique
    modulo 2^32 comme la bibliothèque C d'origine."""
    M = np.int64(1 << 32)
    d = idx.astype(np.int64)
    # 1) premier indice : dérivée -> somme cumulée
    a = np.cumsum(d[:, 0]) % M
    # 2) troisième indice : delta par rapport au premier
    c = (d[:, 2] + a) % M
    # 3) deuxième indice : delta vers le 2e indice du triangle précédent si
    #    même premier indice, sinon vers le premier indice -> somme cumulée
    #    par « séries » de triangles partageant le même premier indice
    start = np.ones(len(a), dtype=bool)
    start[1:] = a[1:] != a[:-1]
    run = np.cumsum(start) - 1
    cs = np.cumsum(d[:, 1])
    first = np.flatnonzero(start)
    base = cs[first] - d[first, 1]          # somme avant chaque série
    b = (cs - base[run] + a[first][run]) % M
    return np.stack([a, b, c], axis=1)


def load_ctm(path: str):
    """Renvoie (vertices float64 (n,3), faces int64 (m,3))."""
    with open(path, "rb") as fh:
        r = _Reader(fh.read())
    if r.raw(4) != b"OCTM":
        raise ValueError("Ce n'est pas un fichier OpenCTM")
    version = r.i32()
    if version != 5:
        raise ValueError(f"Version OpenCTM {version} non gérée (attendu 5)")
    method = r.raw(4)
    n_vert = r.i32()
    n_tri = r.i32()
    r.i32()            # nombre de cartes UV
    r.i32()            # nombre de cartes d'attributs
    r.i32()            # flags (normales)
    r.string()         # commentaire

    if method == b"RAW\x00":
        r.tag("INDX")
        faces = np.frombuffer(r.raw(n_tri * 12), dtype="<u4").reshape(-1, 3)
        r.tag("VERT")
        verts = np.frombuffer(r.raw(n_vert * 12), dtype="<f4").reshape(-1, 3)

    elif method == b"MG1\x00":
        r.tag("INDX")
        faces = _restore_indices(r.packed_ints(n_tri, 3, signed=False))
        r.tag("VERT")
        verts = r.packed_floats(n_vert * 3, 1).reshape(-1, 3)

    elif method == b"MG2\x00":
        r.tag("MG2H")
        prec = r.f32()
        r.f32()                                   # précision des normales
        lo = np.array([r.f32(), r.f32(), r.f32()], dtype=np.float64)
        hi = np.array([r.f32(), r.f32(), r.f32()], dtype=np.float64)
        div = np.array([r.i32(), r.i32(), r.i32()], dtype=np.int64)
        r.tag("VERT")
        iv = r.packed_ints(n_vert, 3, signed=False).astype(np.int64)
        r.tag("GIDX")
        gidx = np.cumsum(r.packed_ints(n_vert, 1, signed=False)[:, 0].astype(np.int64))
        r.tag("INDX")
        faces = _restore_indices(r.packed_ints(n_tri, 3, signed=False))

        # Sommets : entiers relatifs à l'origine de leur cellule de grille.
        # X est codé en delta quand la cellule est la même que la précédente.
        size = (hi - lo) / div
        gz = gidx // (div[0] * div[1])
        rem = gidx - gz * div[0] * div[1]
        gy = rem // div[0]
        gx = rem - gy * div[0]
        same = np.zeros(n_vert, dtype=bool)
        same[1:] = gidx[1:] == gidx[:-1]
        start = ~same
        run = np.cumsum(start) - 1
        cs = np.cumsum(iv[:, 0])
        first = np.flatnonzero(start)
        dx = cs - (cs[first] - iv[first, 0])[run]
        verts = np.empty((n_vert, 3), dtype=np.float64)
        verts[:, 0] = prec * dx + gx * size[0] + lo[0]
        verts[:, 1] = prec * iv[:, 1] + gy * size[1] + lo[1]
        verts[:, 2] = prec * iv[:, 2] + gz * size[2] + lo[2]
    else:
        raise ValueError(f"Compression CTM inconnue : {method!r}")

    faces = np.asarray(faces, dtype=np.int64)
    verts = np.asarray(verts, dtype=np.float64)
    ok = (faces >= 0).all(axis=1) & (faces < len(verts)).all(axis=1)
    if not ok.all():
        raise ValueError("CTM corrompu : indices de triangles hors limites")
    return verts, faces
