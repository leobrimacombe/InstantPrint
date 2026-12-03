"""
METHODE « MINIATURE » — modèle de jeu -> miniature imprimable, fidélité max.

Pensée pour les rips (Star Citizen & co) : soupe de milliers de pièces
ouvertes, vitres en feuille simple face, panneaux qui se chevauchent,
normales incohérentes, antennes sans épaisseur.

Tout est calculé à l'ÉCHELLE D'IMPRESSION (mm réels) : on donne la taille
finale voulue, et la précision est exprimée en mm de l'objet imprimé.

  1. Mise à l'échelle (taille finale), nettoyage.
  2. Grille d'occupation de la surface -> fermeture des petites ouvertures
     -> remplissage depuis l'extérieur : tout ce qui n'est pas atteignable
     de dehors devient PLEIN. Les vitres bloquent le remplissage, donc
     elles deviennent des murs et le cockpit est rempli.
  3. Classement de chaque triangle d'origine : extérieur (on connaît son
     côté « dehors », peu importe ses normales), intérieur (noyé dans le
     plein, ignoré) ou feuille libre (dehors des deux côtés : antenne,
     aileron sans épaisseur) -> épaissie à l'épaisseur minimale imprimable.
  4. Champ de distance signée EXACT près de la surface (distance réelle au
     maillage d'origine) : le marching cubes pose les sommets SUR la
     surface d'origine, sans effet d'escalier et sans lissage.
  5. Arêtes vives : dans chaque cellule traversée par une arête ou un coin,
     on insère un sommet à l'intersection des plans d'origine (QEF, comme
     le « Extended Marching Cubes » de Kobbelt) puis on bascule les arêtes
     pour suivre la crête -> arêtes vraiment nettes, pas chanfreinées.
  6. Allègement par manifold3d (erreur max 0,01 mm, solide garanti).
Le maillage produit est toujours fermé (le marching cubes l'est par
construction) et aux dimensions finales en mm.
"""
import numpy as np
import trimesh


def _p(stage, pct):
    from repair import _p as p
    p(stage, pct)


# ---------------------------------------------------------------------------
# Échantillonnage dense de la surface -> cellules touchées
# ---------------------------------------------------------------------------
def _surface_cells(m, lo, pitch, shape, pct0, pct1, face_mask=None):
    mesh = m if face_mask is None else m.submesh([np.flatnonzero(face_mask)], append=True)
    occ = np.zeros(shape, dtype=bool)
    if len(mesh.faces) == 0:
        return occ
    n = int(min(30_000_000, max(200_000, (mesh.area / (pitch * pitch)) * 8)))
    done = 0
    shp = np.asarray(shape) - 1
    while done < n:
        b = min(4_000_000, n - done)
        pts, _ = trimesh.sample.sample_surface(mesh, b)
        idx = np.floor((pts - lo) / pitch).astype(np.int64)
        np.clip(idx, 0, shp, out=idx)
        occ[idx[:, 0], idx[:, 1], idx[:, 2]] = True
        done += b
        if pct1 > pct0:
            _p("Analyse de la surface", pct0 + int((pct1 - pct0) * done / n))
    # sommets + milieux d'arêtes : coins et arêtes vives garantis
    e = mesh.edges_unique
    extra = np.vstack([mesh.vertices, mesh.vertices[e].mean(axis=1)])
    idx = np.floor((extra - lo) / pitch).astype(np.int64)
    np.clip(idx, 0, shp, out=idx)
    occ[idx[:, 0], idx[:, 1], idx[:, 2]] = True
    return occ


def _lookup(mask, lo, pitch, pts):
    idx = np.floor((pts - lo) / pitch).astype(np.int64)
    ok = np.all((idx >= 0) & (idx < np.asarray(mask.shape)), axis=1)
    out = np.zeros(len(pts), dtype=bool)
    i = idx[ok]
    out[ok] = mask[i[:, 0], i[:, 1], i[:, 2]]
    return out, ok


# ---------------------------------------------------------------------------
# Marching cubes par tranches (mémoire bornée) + soudure des tranches
# ---------------------------------------------------------------------------
def _marching_cubes_chunked(solid, band_idx, band_val, far, chunk=96):
    from skimage import measure
    nx = solid.shape[0]
    flat = np.ravel_multi_index(band_idx.T, solid.shape)
    order = np.argsort(flat, kind="stable")
    flat, band_val = flat[order], band_val[order]
    plane = solid.shape[1] * solid.shape[2]
    verts, faces, nv = [], [], 0
    planes = []
    for a in range(0, nx - 1, chunk):
        b = min(nx - 1, a + chunk)
        f = np.where(solid[a:b + 1], np.float32(far), np.float32(-far))
        s, e = np.searchsorted(flat, [a * plane, (b + 1) * plane])
        loc = flat[s:e] - a * plane
        f.reshape(-1)[loc] = band_val[s:e]
        if f.max() <= 0 or f.min() >= 0:
            continue
        v, fc, _, _ = measure.marching_cubes(f, level=0.0)
        v[:, 0] += a
        planes += [a, b]
        verts.append(v)
        faces.append(fc + nv)
        nv += len(v)
    v = np.vstack(verts)
    fc = np.vstack(faces)
    # seuls les sommets des plans partagés entre tranches existent en double
    # (calculés à l'identique des deux côtés) -> soudure exacte de ceux-là
    on = np.flatnonzero(np.isin(v[:, 0], np.unique(planes)))
    remap = np.arange(len(v))
    if len(on):
        _, first, inv = np.unique(v[on], axis=0, return_index=True, return_inverse=True)
        remap[on] = on[first][inv.reshape(-1)]
    used, fc = np.unique(remap[fc], return_inverse=True)
    fc = fc.reshape(-1, 3)
    v = v[used]
    ok = (fc[:, 0] != fc[:, 1]) & (fc[:, 1] != fc[:, 2]) & (fc[:, 0] != fc[:, 2])
    return v, fc[ok]


# ---------------------------------------------------------------------------
# Arêtes vives : insertion de sommets QEF + bascule d'arêtes (Kobbelt 2001)
# ---------------------------------------------------------------------------
def _sharpen(V, F, N, cos_feat=0.9, margin=0.05, max_k=16):
    """V : sommets en coordonnées de grille, F : faces, N : normale (non
    orientée) de la surface d'origine en chaque sommet. Entièrement
    vectorisé (numpy)."""
    m = len(F)
    cell = np.floor(V[F].mean(axis=1)).astype(np.int64)
    cmin = cell.min(0)
    key = np.ravel_multi_index((cell - cmin).T, cell.max(0) - cmin + 1)
    order = np.argsort(key, kind="stable")
    ks = key[order]
    new_cell = np.r_[True, ks[1:] != ks[:-1]]
    cid_sorted = np.cumsum(new_cell) - 1
    cid = np.empty(m, dtype=np.int64)
    cid[order] = cid_sorted                     # n° de cellule de chaque face
    n_cells = int(cid_sorted[-1]) + 1

    # --- cellules « à arête » : normales qui divergent dans la cellule
    tri_n = N[F]
    ref = np.zeros((n_cells, 3))
    ref[cid_sorted[new_cell]] = tri_n[order[new_cell], 0]
    dots = np.abs(np.einsum("ijk,ik->ij", tri_n, ref[cid]))
    d01 = np.abs(np.einsum("ij,ij->i", tri_n[:, 0], tri_n[:, 1]))
    d12 = np.abs(np.einsum("ij,ij->i", tri_n[:, 1], tri_n[:, 2]))
    d02 = np.abs(np.einsum("ij,ij->i", tri_n[:, 0], tri_n[:, 2]))
    tri_feat = (np.minimum.reduce([d01, d12, d02, dots.min(axis=1)]) < cos_feat)
    feat = np.zeros(n_cells, dtype=bool)
    np.logical_or.at(feat, cid, tri_feat)
    if not feat.any():
        return V, F

    # --- arêtes de bord du patch de chaque cellule (vectorisé)
    ft = np.flatnonzero(feat[cid])              # faces des cellules à arête
    fc = cid[ft]
    tf = F[ft]
    E = np.concatenate([tf[:, [0, 1]], tf[:, [1, 2]], tf[:, [2, 0]]])
    Ec = np.concatenate([fc, fc, fc])
    nV = len(V)
    k_dir = (Ec * nV + E[:, 0]) * nV + E[:, 1]
    k_rev = (Ec * nV + E[:, 1]) * nV + E[:, 0]
    bnd = ~np.isin(k_rev, k_dir)
    bE, bC = E[bnd], Ec[bnd]
    # disque unique : chaque sommet de bord part exactement une fois, et
    # (nb faces) == (nb sommets) - 2  (tous les sommets MC sont sur le bord)
    nT = np.bincount(fc, minlength=n_cells)
    nB = np.bincount(bC, minlength=n_cells)
    start_key = bC * nV + bE[:, 0]
    uk, cnt = np.unique(start_key, return_counts=True)
    bad = np.zeros(n_cells, dtype=bool)
    bad[uk[cnt > 1] // nV] = True
    vk = np.unique(np.concatenate([fc * nV + tf[:, 0], fc * nV + tf[:, 1], fc * nV + tf[:, 2]]))
    nVc = np.bincount(vk // nV, minlength=n_cells)
    ok = feat & ~bad & (nB > 0) & (nB == nVc) & (nT == nVc - 2) & (nVc <= max_k)

    # --- QEF par lots : intersection des plans d'origine (SVD tronquée)
    cells = np.flatnonzero(ok)
    pos = np.full(n_cells, -1, dtype=np.int64)
    pos[cells] = np.arange(len(cells))
    vk = vk[ok[vk // nV]]
    vc, vv = pos[vk // nV], vk % nV
    slot = np.arange(len(vk)) - np.searchsorted(vc, vc)     # vk est trié par cellule
    A = np.zeros((len(cells), max_k, 3))
    Pm = np.zeros((len(cells), max_k, 3))
    A[vc, slot] = N[vv]
    Pm[vc, slot] = V[vv]
    cntv = np.bincount(vc, minlength=len(cells))[:, None]
    mass = Pm.sum(axis=1) / cntv
    bvec = np.einsum("ijk,ijk->ij", A, Pm - mass[:, None, :]) * (np.arange(max_k)[None] < cntv)
    U, S, Vt = np.linalg.svd(A, full_matrices=False)
    Sinv = np.where(S > 0.15 * S[:, :1], 1.0 / np.maximum(S, 1e-12), 0.0)
    x = mass + np.einsum("ikj,ik->ij", Vt, Sinv * np.einsum("ijk,ij->ik", U, bvec))
    c0 = np.zeros((n_cells, 3), dtype=np.int64)
    c0[cid] = cell
    inside = np.all((x >= c0[cells] - margin) & (x <= c0[cells] + 1 + margin), axis=1)
    cells, x = cells[inside], x[inside]
    # Pas de doublon géométrique : deux sommets distincts au même endroit
    # seraient fusionnés à l'écriture du STL (float32) -> arête non-manifold.
    # On écarte un sommet QEF trop proche d'un autre ou d'un sommet existant.
    if len(cells):
        from scipy.spatial import cKDTree
        tol = 2e-3
        near_old = cKDTree(V).query(x, k=1, distance_upper_bound=tol)[0] < tol
        keep = ~near_old
        pairs = cKDTree(x).query_pairs(tol, output_type="ndarray")
        if len(pairs):
            keep[pairs.max(axis=1)] = False
        cells, x = cells[keep], x[keep]
    if not len(cells):
        return V, F
    newid = np.full(n_cells, -1, dtype=np.int64)
    newid[cells] = nV + np.arange(len(cells))

    # --- remplacement : éventail depuis le nouveau sommet sur le bord
    keep_face = newid[cid] < 0
    sel = newid[bC] >= 0
    fan = np.column_stack([newid[bC[sel]], bE[sel, 0], bE[sel, 1]])
    V2 = np.vstack([V, x])
    F2 = np.vstack([F[keep_face], fan])

    # --- bascule d'arêtes : relie deux sommets de crête voisins
    nf0 = int(keep_face.sum())
    a_, b_, c_ = fan[:, 1], fan[:, 2], fan[:, 0]
    n2 = len(V2)
    kd = a_ * n2 + b_
    kr = b_ * n2 + a_
    srt = np.argsort(kd)
    j = np.searchsorted(kd[srt], kr)
    j = np.clip(j, 0, len(kd) - 1)
    has = kd[srt][j] == kr
    t1 = np.flatnonzero(has)
    t2 = srt[j[has]]
    m12 = t1 < t2
    t1, t2 = t1[m12], t2[m12]
    c1, c2 = c_[t1], c_[t2]
    m12 = c1 != c2
    t1, t2, c1, c2 = t1[m12], t2[m12], c1[m12], c2[m12]
    pk = np.minimum(c1, c2) * n2 + np.maximum(c1, c2)
    up, pc = np.unique(pk, return_counts=True)
    single = np.isin(pk, up[pc == 1])
    t1, t2, c1, c2 = t1[single], t2[single], c1[single], c2[single]
    a, b = a_[t1], b_[t1]
    P = V2
    n_old = np.cross(P[a] - P[c1], P[b] - P[c1])
    n1 = np.cross(P[a] - P[c1], P[c2] - P[c1])
    n2v = np.cross(P[b] - P[c2], P[c1] - P[c2])
    good = (np.einsum("ij,ij->i", n1, n_old) > 0) & (np.einsum("ij,ij->i", n2v, n_old) > 0)
    t1, t2, c1, c2, a, b = t1[good], t2[good], c1[good], c2[good], a[good], b[good]
    F2[nf0 + t1] = np.column_stack([c1, a, c2])
    F2[nf0 + t2] = np.column_stack([c2, b, c1])
    return V2, F2


def _is_closed_manifold(F, V=None):
    """Chaque arête orientée apparaît exactement une fois, et son inverse
    aussi -> surface fermée, orientée, sans arête non-manifold. Si V est
    donné, le test est fait APRÈS fusion des sommets confondus en float32,
    c'est-à-dire tel que le slicer lira le STL."""
    if V is not None:
        _, inv = np.unique(np.asarray(V, dtype=np.float32), axis=0, return_inverse=True)
        F = inv.reshape(-1)[F]
    e = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]).astype(np.int64)
    n = int(F.max()) + 1
    key = e[:, 0] * n + e[:, 1]
    rkey = e[:, 1] * n + e[:, 0]
    u = np.unique(key)
    if len(u) != len(key):
        return False
    return bool(np.isin(rkey, u).all())


def _separate_coincident(V, F, delta=1e-3):
    """Écarte de `delta` (mm) les sommets distincts qui tombent au même
    endroit en float32 : chacun recule vers le centre de ses voisins (donc
    dans sa propre nappe). Invisible, mais le STL redevient propre."""
    V = np.array(V, dtype=np.float64)
    _, inv, cnt = np.unique(V.astype(np.float32), axis=0, return_inverse=True,
                            return_counts=True)
    inv = inv.reshape(-1)
    dup = np.flatnonzero(cnt[inv] > 1)
    if not len(dup):
        return V
    e = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    acc = np.zeros_like(V)
    num = np.bincount(e[:, 0], minlength=len(V)).astype(np.float64)
    np.add.at(acc, e[:, 0], V[e[:, 1]])
    c = acc[dup] / np.maximum(num[dup], 1)[:, None]
    d = c - V[dup]
    n = np.linalg.norm(d, axis=1, keepdims=True)
    V[dup] += delta * d / np.maximum(n, 1e-12)
    return V


def _drop_small_components(rem, rel=1e-4):
    """Supprime les composantes fermées négligeables : bulles internes
    (volume négatif), miettes plates (volume ~0). Retirer une composante
    entière ne peut pas casser l'étanchéité du reste."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    Fr = rem.faces
    nvr = len(rem.vertices)
    adj = coo_matrix((np.ones(len(Fr) * 2), (np.r_[Fr[:, 0], Fr[:, 1]], np.r_[Fr[:, 1], Fr[:, 2]])),
                     shape=(nvr, nvr))
    ncomp, lab = connected_components(adj, directed=False)
    if ncomp <= 1:
        return rem
    tri = rem.vertices[Fr]
    fvol = np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])) / 6.0
    cvol = np.bincount(lab[Fr[:, 0]], weights=fvol, minlength=ncomp)
    keepc = cvol > max(1e-9, rel * cvol.max())
    out = rem.copy()
    out.update_faces(keepc[lab[Fr[:, 0]]])
    out.remove_unreferenced_vertices()
    return out


def _simplify_safe(rem, tol):
    """Allègement manifold3d (erreur max `tol` mm) qui ne rend JAMAIS un
    STL invalide : vérification après passage en float32, réparation des
    points confondus, sinon tolérance réduite, sinon pas d'allègement."""
    if tol <= 0:
        return rem
    try:
        import manifold3d as mf
        man = mf.Manifold(mf.Mesh(
            vert_properties=np.ascontiguousarray(rem.vertices, dtype=np.float32),
            tri_verts=np.ascontiguousarray(rem.faces, dtype=np.uint32)))
        if man.status() != mf.Error.NoError:
            return rem
        for t in (tol, tol / 2, tol / 4):
            out = man.simplify(float(t)).to_mesh()
            V = np.asarray(out.vert_properties, dtype=np.float64)[:, :3]
            F = np.asarray(out.tri_verts, dtype=np.int64)
            if not len(F):
                continue
            if not _is_closed_manifold(F, V):
                V = _separate_coincident(V, F)
            if _is_closed_manifold(F, V):
                return trimesh.Trimesh(V, F, process=False)
    except Exception:
        pass
    return rem


# ---------------------------------------------------------------------------
# Méthode principale
# ---------------------------------------------------------------------------
def miniature(path: str, size_mm: float = 150.0, detail_mm: float = 0.1,
              close_mm: float = 0.6, min_thick_mm: float = 0.4,
              sharp: float = 1.0, simplify_mm: float = 0.01,
              max_cells: float = 300e6) -> trimesh.Trimesh:
    import igl
    from scipy import ndimage
    from repair import _load

    _p("Lecture du modèle", 2)
    m = _load(path)
    m.update_faces(m.nondegenerate_faces())
    m.update_faces(m.unique_faces())
    m.remove_unreferenced_vertices()
    # échelle d'impression : la plus grande dimension = size_mm
    m.apply_translation(-m.bounds[0])
    m.apply_scale(float(size_mm) / float(m.extents.max()))

    pitch = float(detail_mm)
    pad = 4
    k = int(np.ceil(max(0.0, float(close_mm)) / pitch))
    k = min(k, 12)
    while True:
        pad = k + 4
        shape = tuple((np.ceil(m.extents / pitch).astype(int) + 2 * pad).tolist())
        if np.prod(shape, dtype=np.float64) <= max_cells:
            break
        pitch *= 1.1                       # mémoire : on dégrade un peu
        k = min(12, int(np.ceil(max(0.0, float(close_mm)) / pitch)))
    lo = np.full(3, -pad * pitch)          # coin de la grille (bounds[0] = 0)
    # échantillon de la cellule i = son CENTRE : lo + (i + 0.5) * pitch
    center = lambda idx: lo + (np.asarray(idx, dtype=np.float64) + 0.5) * pitch

    # 1-2. occupation, fermeture des ouvertures, remplissage depuis dehors
    surf = _surface_cells(m, lo, pitch, shape, 5, 25)
    _p(f"Bouchage des ouvertures (≤{close_mm:g} mm)", 27)
    work = ndimage.binary_dilation(surf, iterations=k) if k > 0 else surf.copy()
    _p("Détection de l'extérieur", 35)
    lbl, _ = ndimage.label(~work)
    outside = lbl == lbl[0, 0, 0]
    del lbl, work
    back_idx = None
    outside0 = None
    if k > 0:
        # Retour à la surface SANS traverser les murs : l'extérieur regagne
        # tout l'espace libre proche (coins rentrants inclus — une érosion
        # classique les laisserait comblés en congé « en escalier »). Ce qui
        # a ainsi pénétré jusqu'à une cavité intérieure est un vrai trou :
        # on l'annule -> le trou reste bouché.
        _p("Retour à la surface", 42)
        outside0 = outside.copy()          # extérieur « sûr » (jamais dans la coque)
        free_sp = ~surf
        grown = ndimage.binary_dilation(outside, iterations=3 * k, mask=free_sp)
        cavity = free_sp & ~grown
        del free_sp
        added = grown & ~outside
        # annulation LOCALE : seulement ce qui est à portée de la cavité en
        # restant dans la zone regagnée (le canal du trou et ses abords)
        back_idx = None
        if cavity.any():
            back = ndimage.binary_dilation(cavity, iterations=3 * k + 1,
                                           mask=added | cavity) & added
            grown &= ~back
            back_idx = np.argwhere(back)
            del back
        del added, cavity
        outside = grown
        del grown
    solid = ~outside
    del outside
    _p("Nettoyage des débris", 48)
    lbl, n = ndimage.label(solid)
    if n > 1:
        cnt = np.bincount(lbl.ravel())
        cnt[0] = 0
        keep = cnt >= max(27, int(0.0002 * cnt.max()))
        solid = keep[lbl]
    del lbl

    # 3. classement des triangles par sondage de part et d'autre
    _p("Classement des faces", 52)
    fn = m.face_normals
    tc = m.triangles_center
    h = max(2.0 * pitch, 0.5 * float(min_thick_mm))
    V = np.ascontiguousarray(m.vertices, dtype=np.float64)
    F = np.ascontiguousarray(m.faces, dtype=np.int64)

    h2 = (k + 2) * pitch

    def classify(sol):
        in_p, _ = _lookup(sol, lo, pitch, tc + h * fn)
        in_m, _ = _lookup(sol, lo, pitch, tc - h * fn)
        out_p, out_m = ~in_p, ~in_m
        if outside0 is not None:
            # 2e sonde, plus loin, dans l'extérieur sûr : un côté de coque
            # recouvert par un bouchage reste reconnu comme « dehors »
            o_p, _ = _lookup(outside0, lo, pitch, tc + h2 * fn)
            o_m, _ = _lookup(outside0, lo, pitch, tc - h2 * fn)
            out_p |= o_p
            out_m |= o_m
        # orienté : un côté dehors, l'autre plein ; libre : dehors des 2 côtés
        return out_p ^ out_m, out_p & out_m, np.where(out_p, 1.0, -1.0)

    oriented, free, nsign = classify(solid)

    # Zone autour des trous annulée par prudence : chaque cellule y est
    # tranchée par la GÉOMÉTRIE — du côté extérieur de la face orientée la
    # plus proche, elle redevient dehors. Le trou est bouché à fleur de la
    # coque au lieu de laisser une excroissance.
    if back_idx is not None and len(back_idx):
        _p("Bouchage à fleur des trous", 54)
        Q = np.ascontiguousarray(center(back_idx))
        out_cells = np.zeros(len(Q), dtype=bool)
        for i in range(0, len(Q), 2_000_000):
            sq, tri, C = igl.point_mesh_squared_distance(Q[i:i + 2_000_000], V, F)
            side = np.einsum("ij,ij->i", C - Q[i:i + 2_000_000],
                             fn[tri] * nsign[tri][:, None])
            out_cells[i:i + 2_000_000] = oriented[tri] & (side < 0)
        bo = back_idx[out_cells]
        solid[bo[:, 0], bo[:, 1], bo[:, 2]] = False
        oriented, free, nsign = classify(solid)
    del back_idx, outside0

    t_half = 0.5 * float(min_thick_mm)
    if free.any() and t_half > 0:
        _p("Épaississement des parties trop fines", 56)
        fsurf = _surface_cells(m, lo, pitch, shape, 0, 0, face_mask=free)
        r = int(np.ceil(t_half / pitch))
        solid |= ndimage.binary_dilation(fsurf, iterations=r) if r > 0 else fsurf
        del fsurf

    # 4. champ de distance signée exact dans une bande autour de la surface
    _p("Champ de distance exact", 60)
    boundary = solid ^ ndimage.binary_erosion(solid)
    boundary |= ndimage.binary_dilation(solid) ^ solid
    band = ndimage.binary_dilation(boundary, iterations=1)
    del boundary
    bi = np.argwhere(band)
    del band
    vals = np.empty(len(bi), dtype=np.float32)
    far = np.float32(3.0 * pitch)
    eps = 0.02 * pitch
    step = 2_000_000
    for i in range(0, len(bi), step):
        _p("Champ de distance exact", 60 + int(15 * i / max(1, len(bi))))
        idx = bi[i:i + step]
        Q = np.ascontiguousarray(center(idx))
        sq, tri, C = igl.point_mesh_squared_distance(Q, V, F)
        d = np.sqrt(np.maximum(sq, 0.0))
        msk = solid[idx[:, 0], idx[:, 1], idx[:, 2]]
        s_mask = np.where(msk, 1.0, -1.0)
        # côté exact pour les faces extérieures (normale réorientée vers dehors)
        side = np.einsum("ij,ij->i", C - Q, fn[tri] * nsign[tri][:, None])
        exact = oriented[tri] & (d <= 1.5 * pitch)
        fr = free[tri] & (t_half > 0)
        v = np.where(exact, np.where(side >= 0, 1.0, -1.0) * np.maximum(d, eps),
                     s_mask * np.maximum(d, eps))
        # feuilles libres : surface décalée de t_half (épaisseur imprimable)
        v = np.where(fr & ~exact, t_half - d, v)
        v = np.clip(v, -far, far)
        # jamais exactement 0 : un sommet collé à un coin de la grille
        # dégénère (arêtes non-manifold)
        v = np.where(v >= 0, np.maximum(v, eps), np.minimum(v, -eps))
        vals[i:i + step] = v.astype(np.float32)

    # 5. surface
    _p("Reconstruction de la surface", 76)
    Vg, Fg = _marching_cubes_chunked(solid, bi, vals, far)
    del solid, bi, vals

    if sharp and float(sharp) > 0:
        _p("Arêtes vives", 84)
        Qw = lo + (Vg + 0.5) * pitch
        _, tri, _ = igl.point_mesh_squared_distance(np.ascontiguousarray(Qw), V, F)
        Nv = fn[tri]
        try:
            V2, F2 = _sharpen(Vg, Fg, Nv)
            if _is_closed_manifold(F2, lo + (V2 + 0.5) * pitch):   # sinon on annule
                Vg, Fg = V2, F2
        except Exception:
            pass

    rem = trimesh.Trimesh(lo + (Vg + 0.5) * pitch, Fg, process=False)
    if rem.volume < 0:
        rem.invert()
    # bulles internes (volume négatif) et poussières -> supprimées
    _p("Nettoyage final", 90)
    rem = _drop_small_components(rem)

    # 6. allègement sans perte : manifold3d simplifie en GARANTISSANT un
    # solide valide, avec une erreur max imposée (bien sous la résolution
    # de n'importe quelle imprimante)
    _p("Allègement", 93)
    rem = _drop_small_components(_simplify_safe(rem, float(simplify_mm)))
    _p("Finalisation", 98)
    if not _is_closed_manifold(rem.faces, rem.vertices):
        rem = trimesh.Trimesh(_separate_coincident(rem.vertices, rem.faces),
                              rem.faces, process=False)
    return rem
