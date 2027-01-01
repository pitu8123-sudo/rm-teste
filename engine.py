"""Motor de digitalização automática. Todas as coordenadas internas estão em
pixels de 0,1 mm, que é a mesma unidade do formato PES."""
import math

import cv2
import numpy as np
import pyembroidery as pe
from PIL import Image, ImageOps
from skimage.color import deltaE_ciede2000
from skimage.morphology import skeletonize

PPM = 10                    # pixels por milímetro
HOOP_MM = 1000.0            # permite PES até 100 cm; máquina/bastidor pode ser menor
INTERNAL_MM = 100.0         # processamento interno limitado; coordenadas são ampliadas no final
FILL_STITCH = 3.0 * PPM     # comprimento do ponto de preenchimento
RUN_STITCH = 2.2 * PPM
PULL = 0.2 * PPM            # compensação de repuxo (cada ponta)
OVERLAP = 2                 # sobreposição sob a cor vizinha (px)
UNDER_SPACING = 2.2 * PPM
SATIN_MAX = 4.0 * PPM       # acima disso vira preenchimento
BEAN_MAX = 1.0 * PPM        # abaixo disso vira ponto corrido triplo
# Preserva detalhes pequenos, como brilhos brancos dos olhos e bochechas.
MIN_AREA = int(0.50 * PPM * PPM)
MAX_STITCHES = 60_000
SIMILAR_DE = 4.0            # só une tons realmente quase idênticos


def _disk(mm):
    r = max(1, int(round(mm * PPM / 2)))
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))


# ---------------------------------------------------------------- imagem
def prepare(img, width_mm, height_mm, background_color="#ffffff"):
    """Remove o fundo, recorta no desenho e ajusta ao tamanho SEM distorcer."""
    img = ImageOps.exif_transpose(img).convert("RGBA")
    img.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
    arr = np.array(img)
    rgb, alpha = arr[..., :3], arr[..., 3]

    selected_background = None
    if isinstance(background_color, str) and len(background_color) == 7 and background_color.startswith("#"):
        try:
            selected_background = np.array([
                int(background_color[1:3], 16),
                int(background_color[3:5], 16),
                int(background_color[5:7], 16),
            ], dtype=np.float32)
        except ValueError:
            selected_background = None

    if selected_background is not None and (alpha < 128).mean() > 0.01:
        alpha_f = alpha.astype(np.float32) / 255
        rgb = (rgb.astype(np.float32) * alpha_f[..., None] +
               selected_background * (1 - alpha_f[..., None])).astype(np.uint8)
        alpha = np.full_like(alpha, 255)

    if (alpha < 128).mean() > 0.01:
        fg = alpha >= 128
    else:
        border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
        ref = np.median(border, axis=0)
        near = (np.linalg.norm(rgb.astype(float) - ref, axis=2) <= 38).astype(np.uint8)
        _, lab = cv2.connectedComponents(near, connectivity=4)
        edge = np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
        fg = ~(np.isin(lab, edge[edge != 0]) & (near > 0))

    if selected_background is not None:
        border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
        current_ref = np.median(border, axis=0)
        near_current = (np.linalg.norm(rgb.astype(float) - current_ref, axis=2) <= 38).astype(np.uint8)
        _, current_lab = cv2.connectedComponents(near_current, connectivity=4)
        current_edge = np.unique(np.concatenate([
            current_lab[0], current_lab[-1], current_lab[:, 0], current_lab[:, -1]
        ]))
        current_bg = np.isin(current_lab, current_edge[current_edge != 0]) & (near_current > 0)
        rgb[current_bg] = selected_background.astype(np.uint8)
        border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
        ref = np.median(border, axis=0)
        near = (np.linalg.norm(rgb.astype(float) - ref, axis=2) <= 38).astype(np.uint8)
        _, lab = cv2.connectedComponents(near, connectivity=4)
        edge = np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
        fg = ~(np.isin(lab, edge[edge != 0]) & (near > 0))

    ys, xs = np.nonzero(fg)
    if len(xs) < 50:
        raise ValueError("Não foi possível identificar o desenho. Use fundo liso.")
    box = (slice(ys.min(), ys.max() + 1), slice(xs.min(), xs.max() + 1))
    rgb, fg = rgb[box], fg[box]

    h, w = fg.shape
    # folga para a compensação de repuxo não sair do bastidor
    margin = 1.0 if width_mm > 1.0 and height_mm > 1.0 else 0.0
    scale = min((width_mm - margin) * PPM / w, (height_mm - margin) * PPM / h)
    if width_mm >= INTERNAL_MM and height_mm >= INTERNAL_MM:
        scale = min(scale, 128 / w, 128 / h)
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
    rgb = cv2.resize(rgb, size, interpolation=interp)
    fg = cv2.resize(fg.astype(np.uint8) * 255, size, interpolation=cv2.INTER_LINEAR) > 127
    pad = 10 if width_mm >= 10 and height_mm >= 10 else 2
    rgb = cv2.copyMakeBorder(rgb, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    fg = np.pad(fg, pad)
    return rgb, fg


# ---------------------------------------------------------------- cores
def segment(rgb, fg, color_count):
    """Agrupa cores (espaço Lab), converte para linhas Brother e limpa ruído."""
    smooth = cv2.bilateralFilter(rgb, 7, 40, 7)
    lab = cv2.cvtColor(smooth.astype(np.float32) / 255, cv2.COLOR_RGB2LAB)
    data = lab[fg]
    # treina só em áreas lisas, para o antisserrilhado não virar uma "cor"
    gray = cv2.cvtColor(smooth, cv2.COLOR_RGB2GRAY)
    flat = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) < 24
    train = lab[fg & flat]
    if len(train) < 500:
        train = data
    k = min(color_count, len(np.unique(train.round(), axis=0)))
    cv2.setRNGSeed(7)
    _, _, centers = cv2.kmeans(
        train, k, None,
        (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.5),
        4, cv2.KMEANS_PP_CENTERS)

    # destaques: área viva que nenhum grupo representa bem (ex.: corações)
    for _ in range(2):
        resid = np.min([((lab - c) ** 2).sum(axis=2) for c in centers], axis=0)
        chroma = np.hypot(lab[..., 1], lab[..., 2])
        odd = (resid > 90) & fg & flat & (chroma > 40) & (lab[..., 0] > 40)
        odd = cv2.morphologyEx(odd.astype(np.uint8), cv2.MORPH_OPEN, _disk(1.2))
        if odd.sum() < 15 * PPM * PPM:
            break
        centers = np.vstack([centers, np.median(lab[odd > 0], axis=0)]).astype(np.float32)
    threads = pe.EmbThreadPec.get_thread_set()[1:]
    table = np.array([[[t.get_red(), t.get_green(), t.get_blue()] for t in threads]],
                     np.float32) / 255
    table = cv2.cvtColor(table, cv2.COLOR_RGB2LAB)[0]
    # cores que caem na mesma linha são unidas
    # Associa cada grupo a uma linha Brother diferente. Sem isso, pele e
    # roupa podem cair na mesma linha mesmo quando são cores distintas.
    costs = np.stack([((table - c) ** 2).sum(axis=1) for c in centers])
    chosen = [-1] * len(centers)
    pairs = sorted((float(costs[i, j]), i, j)
                   for i in range(len(centers)) for j in range(len(threads)))
    assigned_centers, assigned_threads = set(), set()
    for _, i, j in pairs:
        if i not in assigned_centers and j not in assigned_threads:
            chosen[i] = j
            assigned_centers.add(i)
            assigned_threads.add(j)
        if len(assigned_centers) == len(centers):
            break
    dist = np.stack([((lab - centers[i]) ** 2).sum(axis=2) for i in range(len(centers))])
    nearest = np.argmin(dist, axis=0)
    # tons muito próximos passam para a linha que cobre a maior área
    area = {}
    for n, t in enumerate(chosen):
        area[t] = area.get(t, 0) + int(((nearest == n) & fg).sum())
    keep, swap = [], {}
    for t in sorted(area, key=lambda t: (-area[t], t)):
        near = [(float(deltaE_ciede2000(table[t], table[k])), k) for k in keep]
        diff, k = min(near, default=(float("inf"), None))
        if diff < SIMILAR_DE:
            swap[t] = k
        else:
            keep.append(t)
    chosen = [swap.get(t, t) for t in chosen]
    used = sorted(set(chosen))
    labels = np.searchsorted(used, np.array(chosen))[nearest]

    # voto por vizinhança: alisa bordas sem apagar traços
    votes = np.stack([cv2.GaussianBlur((labels == i).astype(np.float32), (0, 0), 1.1)
                      for i in range(len(used))])
    labels = np.where(fg, np.argmax(votes, axis=0), -1).astype(np.int16)

    # manchinhas passam para a cor vizinha em vez de virarem buracos
    small = np.zeros(fg.shape, bool)
    for i in range(len(used)):
        n, comp, stats, _ = cv2.connectedComponentsWithStats(
            (labels == i).astype(np.uint8), connectivity=8)
        bad = np.nonzero(stats[:, cv2.CC_STAT_AREA] < MIN_AREA)[0]
        small |= np.isin(comp, bad[bad != 0])
    if small.any():
        labels[small] = -1
        for _ in range(30):
            todo = fg & (labels < 0)
            if not todo.any():
                break
            for i in range(len(used)):
                grow = cv2.dilate((labels == i).astype(np.uint8), np.ones((3, 3), np.uint8))
                labels[todo & (labels < 0) & (grow > 0)] = i
    return labels, [threads[i] for i in used]


# ---------------------------------------------------------------- pontos
class Sewer:
    def __init__(self):
        self.pattern = pe.EmbPattern()
        self.pos = None
        self.count = 0
        self.stitch_count = 0
        self.mask = None
        self.features = {
            "underlay_stitches": 0,
            "satin_stitches": 0,
            "pull_compensated_regions": 0,
            "tie_off_stitches": 0,
            "trims": 0,
        }

    def _add(self, cmd, p):
        self.pattern.add_stitch_absolute(cmd, float(p[0]), float(p[1]))
        self.count += 1
        if (cmd & pe.COMMAND_MASK) == pe.STITCH:
            self.stitch_count += 1
        if self.count > MAX_STITCHES:
            raise ValueError("Matriz muito complexa. Reduza o tamanho ou as cores.")

    def _lock(self, p, toward):
        """Arremate: pequeno vai-e-volta para a linha não desmanchar."""
        v = np.subtract(toward, p).astype(float)
        n = np.linalg.norm(v)
        if n < 1:
            return
        q = np.add(p, v / n * min(n, 0.7 * PPM))
        for t in (p, q, p):
            self._add(pe.STITCH, t)
            self.features["tie_off_stitches"] += 1

    def path(self, pts, max_len, link=2.5 * PPM):
        """Costura um caminho contínuo; salta (com arremate e corte) se longe."""
        if len(pts) < 2:
            return
        start = np.array(pts[0], float)
        if self.pos is not None and self._inside(self.pos, start):
            self.path([self.pos, start], RUN_STITCH, link=float("inf"))
        if self.pos is None or np.linalg.norm(start - self.pos) > link:
            self.end()
            self._add(pe.JUMP, start)
            self.pos = start
            self._lock(start, pts[1])
        for p in pts:
            p = np.array(p, float)
            d = np.linalg.norm(p - self.pos)
            if d < 0.4 * PPM:
                continue
            steps = max(1, math.ceil(d / max_len))
            for i in range(1, steps + 1):
                self._add(pe.STITCH, self.pos + (p - self.pos) * i / steps)
            self.pos = p
        self.last_dir = (np.array(pts[-2], float), np.array(pts[-1], float))

    def _inside(self, a, b):
        d = np.linalg.norm(b - a)
        if self.mask is None or not 2.5 * PPM < d < 12 * PPM:
            return False
        q = np.rint(a + (b - a) * np.linspace(0, 1, int(d / 3) + 2)[:, None]).astype(int)
        q = np.clip(q, 0, [self.mask.shape[1] - 1, self.mask.shape[0] - 1])
        return (self.mask[q[:, 1], q[:, 0]] > 0).mean() > 0.95

    def end(self):
        if self.pos is not None:
            self._lock(self.pos, self.last_dir[0])
            self._add(pe.TRIM, self.pos)
            self.features["trims"] += 1
            self.pos = None


def _resample(poly, step, closed=True):
    pts = np.asarray(poly, float)
    if closed:
        pts = np.vstack([pts, pts[:1]])
    d = np.r_[0, np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))]
    if d[-1] == 0:
        return pts[:1]
    s = np.linspace(0, d[-1], max(2, int(math.ceil(d[-1] / step)) + 1))
    return np.c_[np.interp(s, d, pts[:, 0]), np.interp(s, d, pts[:, 1])]


def _polygons(mask):
    contours, _ = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_TC89_L1)
    return [cv2.approxPolyDP(c, 1.0, True).reshape(-1, 2).astype(float)
            for c in contours if len(c) >= 3]


def _sections(polys, angle, spacing, pull):
    """Linhas de varredura exatas, agrupadas em seções que se costuram sem saltos."""
    c, s = math.cos(angle), math.sin(angle)
    rot = np.array([[c, s], [-s, c]])
    rp = [p @ rot.T for p in polys]
    a = np.vstack(rp)
    b = np.vstack([np.roll(p, -1, axis=0) for p in rp])
    y0, y1 = a[:, 1].min(), a[:, 1].max()
    sections, active = [], []
    for y in np.arange(y0 + spacing / 2, y1, spacing):
        hit = (a[:, 1] <= y) != (b[:, 1] <= y)
        x = np.sort(a[hit, 0] + (y - a[hit, 1]) * (b[hit, 0] - a[hit, 0])
                    / (b[hit, 1] - a[hit, 1]))
        segs = [(x[i] - pull, x[i + 1] + pull, y) for i in range(0, len(x) - 1, 2)
                if x[i + 1] - x[i] >= 0.4 * PPM]
        nxt, free = [], list(active)
        for seg in segs:
            for sec in free:
                l, r, _ = sec[-1]
                if seg[0] <= r and seg[1] >= l:
                    sec.append(seg)
                    free.remove(sec)
                    nxt.append(sec)
                    break
            else:
                sec = [seg]
                sections.append(sec)
                nxt.append(sec)
        active = nxt
    return sections, rot


def _fill_path(section, rot, stagger=True):
    """Zigue-zague com furos deslocados fileira a fileira (textura de tatami)."""
    out = []
    for i, (l, r, y) in enumerate(section):
        xs = [l]
        if stagger:
            off = (i % 4) * FILL_STITCH / 4
            x = math.floor((l - off) / FILL_STITCH) * FILL_STITCH + off + FILL_STITCH
            while x < r - 0.8 * PPM:
                if x > l + 0.8 * PPM:
                    xs.append(x)
                x += FILL_STITCH
        xs.append(r)
        if i % 2:
            xs.reverse()
        out += [(x, y) for x in xs]
    return np.array(out) @ rot


def _sew_sections(sewer, sections, rot, max_len, stagger=True):
    todo = [_fill_path(s, rot, stagger) for s in sections]
    while todo:  # sempre a seção mais próxima
        if sewer.pos is None:
            i, flip = 0, False
        else:
            ends = [(np.linalg.norm(p[j] - sewer.pos), i, j == -1)
                    for i, p in enumerate(todo) for j in (0, -1)]
            _, i, flip = min(ends)
        p = todo.pop(i)
        sewer.path(p[::-1] if flip else p, max_len)


def fill_region(sewer, mask, spacing):
    polys = _polygons(mask)
    if not polys:
        return
    m = cv2.moments(mask, binaryImage=True)
    axis = 0.5 * math.atan2(2 * m["mu11"], m["mu20"] - m["mu02"])
    elong = math.hypot(2 * m["mu11"], m["mu20"] - m["mu02"]) / max(1.0, m["mu20"] + m["mu02"])
    angle = axis if elong > 0.2 else math.radians(45)
    if 2 * cv2.distanceTransform(mask, cv2.DIST_L2, 3).max() < SATIN_MAX:
        angle = axis + math.pi / 2
    sewer.mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))

    inner = cv2.erode(mask, _disk(1.0))
    inner_polys = _polygons(inner)
    if inner_polys:  # base de sustentação (underlay): contorno + grade aberta
        underlay_start = sewer.stitch_count
        for poly in inner_polys:
            sewer.path(_resample(poly, RUN_STITCH), RUN_STITCH)
        secs, rot = _sections(inner_polys, angle + math.pi / 2, UNDER_SPACING, 0)
        _sew_sections(sewer, secs, rot, FILL_STITCH, stagger=False)
        sewer.features["underlay_stitches"] += sewer.stitch_count - underlay_start
    secs, rot = _sections(polys, angle, spacing, PULL)
    _sew_sections(sewer, secs, rot, FILL_STITCH * 1.2)
    sewer.features["pull_compensated_regions"] += 1
    sewer.mask = None


def _trace(skel):
    """Transforma o esqueleto (1 px) em caminhos, percorrendo todas as ligações."""
    pix = {(int(x), int(y)) for y, x in zip(*np.nonzero(skel))}
    graph = {p: set() for p in pix}
    for x, y in pix:
        for dx, dy in ((1, 0), (0, 1), (1, 1), (-1, 1)):
            q = (x + dx, y + dy)
            # diagonal só quando não há ligação reta, para não formar triângulos
            if q in pix and not (dx and dy and ((x + dx, y) in pix or (x, y + dy) in pix)):
                graph[(x, y)].add(q)
                graph[q].add((x, y))
    paths = []
    order = sorted(pix, key=lambda p: (len(graph[p]) % 2 == 0, p[1], p[0]))
    for start in order:
        while graph[start]:
            path = [start]
            while graph[path[-1]]:
                here, back = path[-1], path[max(0, len(path) - 8)]
                d = (here[0] - back[0], here[1] - back[1])
                q = max(graph[here], key=lambda o: ((o[0] - here[0]) * d[0]
                                                    + (o[1] - here[1]) * d[1], o))
                graph[here].discard(q)
                graph[q].discard(here)
                path.append(q)
            if len(path) >= 6:
                paths.append(np.array(path, float))
    return paths


def line_region(sewer, mask, spacing):
    """Traços finos: ponto cetim (satin); traços finíssimos: corrido triplo."""
    dist = cv2.distanceTransform(mask, cv2.DIST_L2, 5)
    paths = _trace(skeletonize(mask > 0))
    while paths:
        if sewer.pos is None:
            i, flip = 0, False
        else:
            _, i, flip = min((np.linalg.norm(p[j] - sewer.pos), i, j == -1)
                             for i, p in enumerate(paths) for j in (0, -1))
        p = paths.pop(i)
        if flip:
            p = p[::-1]
        ij = p.astype(int)
        width = 2 * float(np.median(dist[ij[:, 1], ij[:, 0]]))
        smooth = p.copy()
        if len(p) > 8:
            kernel = np.ones(7) / 7
            for c in (0, 1):
                smooth[:, c] = np.convolve(np.pad(p[:, c], 3, mode="edge"), kernel, "valid")
        if width <= BEAN_MAX:
            r = _resample(smooth, RUN_STITCH, closed=False)
            sewer.path(np.vstack([r, r[::-1][1:], r[1:]]), RUN_STITCH)
            continue
        centre = _resample(smooth, spacing / 2, closed=False)
        if len(centre) < 2:
            continue
        under = _resample(smooth, RUN_STITCH, closed=False)
        underlay_start = sewer.stitch_count
        sewer.path(np.vstack([under, under[::-1]]), RUN_STITCH)
        sewer.features["underlay_stitches"] += sewer.stitch_count - underlay_start
        tangent = np.gradient(centre, axis=0)
        tangent /= np.maximum(np.linalg.norm(tangent, axis=1, keepdims=True), 1e-6)
        normal = np.c_[-tangent[:, 1], tangent[:, 0]]
        side = np.where(np.arange(len(centre)) % 2, 1, -1)[:, None]
        half = min(width, SATIN_MAX) / 2 + PULL
        satin_start = sewer.stitch_count
        sewer.path(centre + normal * side * half, SATIN_MAX + 2 * PULL)
        sewer.features["satin_stitches"] += sewer.stitch_count - satin_start
        sewer.features["pull_compensated_regions"] += 1


def line_art(rgb, fg, skip):
    """Acha os traços escuros do original (boca, nariz, dedos, contornos)."""
    light = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)[..., 0]
    light = cv2.GaussianBlur(light, (0, 0), 0.6)
    hat = cv2.morphologyEx(light, cv2.MORPH_BLACKHAT, _disk(1.6))
    inside = cv2.erode(fg.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    edge = fg & ~inside
    weak = ((hat > 9) & fg & (light < 215)) | (edge & (light < 225))
    strong = hat > 22
    n, comp, stats, _ = cv2.connectedComponentsWithStats(weak.astype(np.uint8))
    keep = np.unique(comp[strong & weak])
    keep = keep[(keep > 0)]
    keep = keep[stats[keep, cv2.CC_STAT_AREA] >= int(0.7 * PPM * PPM)]
    lines = np.isin(comp, keep) & ~skip
    lines = cv2.morphologyEx(lines.astype(np.uint8) * 255, cv2.MORPH_CLOSE, _disk(0.5))
    return [p for p in _trace(skeletonize(lines > 0))
            if np.linalg.norm(np.diff(p, axis=0), axis=1).sum() >= 2.4 * PPM]


def outline_thread(rgb, path, threads):
    """Tom escuro da própria região: rosa no rosa, marrom na pele e no cabelo."""
    ij = path.astype(int)
    colour = np.median(rgb[ij[:, 1], ij[:, 0]], axis=0).astype(np.float32) * 0.9
    table = np.array([[[t.get_red(), t.get_green(), t.get_blue()] for t in threads]],
                     np.float32) / 255
    table = cv2.cvtColor(table, cv2.COLOR_RGB2LAB)[0]
    target = cv2.cvtColor(colour[None, None] / 255, cv2.COLOR_RGB2LAB)[0, 0]
    return threads[int(np.argmin(((table - target) ** 2).sum(axis=1)))]


def digitize(
    img, width_cm, height_cm, color_count, spacing_mm, outline=True,
    outline_color=None, outline_width="medium", manual_strokes=None,
    background_color="#ffffff"
):
    target_width_mm = width_cm * 10
    target_height_mm = height_cm * 10
    internal_width_mm = min(target_width_mm, INTERNAL_MM)
    internal_height_mm = min(target_height_mm, INTERNAL_MM)
    rgb, fg = prepare(
        img, internal_width_mm, internal_height_mm,
        background_color
    )
    labels, threads = segment(rgb, fg, color_count)
    spacing = spacing_mm * PPM

    dark = lambda i: threads[i].get_red() + threads[i].get_green() + threads[i].get_blue()
    fills, lines = [], []
    for i in range(len(threads)):
        mask = (labels == i).astype(np.uint8) * 255
        # só as cores escuras viram traço; as claras são preenchidas por inteiro
        if dark(i) <= 150:
            wide = cv2.morphologyEx(mask, cv2.MORPH_OPEN, _disk(2.4))
            thin = cv2.subtract(mask, wide)
            n, comp, stats, _ = cv2.connectedComponentsWithStats(thin, connectivity=8)
            for j in range(1, n):
                if max(stats[j, cv2.CC_STAT_WIDTH], stats[j, cv2.CC_STAT_HEIGHT]) < 4 * PPM:
                    wide[comp == j] = 255
                    thin[comp == j] = 0
            if thin.any():
                lines.append((int((thin > 0).sum()), i, thin))
            mask = wide
        n, comp, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for j in range(1, n):
            if stats[j, cv2.CC_STAT_AREA] >= MIN_AREA:
                fills.append((int(stats[j, cv2.CC_STAT_AREA]), i,
                              (comp == j).astype(np.uint8) * 255))

    sewer = Sewer()
    used = []

    def change(i):
        if used and used[-1] == i:
            return
        sewer.end()
        if used:
            sewer._add(pe.COLOR_CHANGE, (0, 0))
        used.append(i)
        sewer.pattern.add_thread(threads[i])

    dark = lambda i: threads[i].get_red() + threads[i].get_green() + threads[i].get_blue()
    # Preenchimentos primeiro (cor com mais área antes), traços por cima.
    area = {i: sum(a for a, c, _ in fills if c == i) for _, i, _ in fills}
    order = sorted(area, key=area.get, reverse=True)
    for n, i in enumerate(order):
        later = np.isin(labels, order[n + 1:] + [c for _, c, _ in lines])
        for a, c, mask in sorted(fills, key=lambda f: -f[0]):
            if c != i:
                continue
            under = cv2.dilate(mask, np.ones((2 * OVERLAP + 1,) * 2, np.uint8))
            mask = mask | (under & (later.astype(np.uint8) * 255))
            change(i)
            fill_region(sewer, mask, spacing)
    for _, i, mask in sorted(lines, key=lambda l: -dark(l[1])):
        change(i)
        line_region(sewer, mask, spacing)

    if outline:
        skip = np.zeros(fg.shape, bool)
        for _, _, mask in lines:
            skip |= cv2.dilate(mask, _disk(1.0)) > 0
        groups = {}
        selected_thread = None
        if outline_color:
            selected_thread = pe.EmbThread()
            selected_thread.set_hex_color(outline_color)
            threads.append(selected_thread)
        for path in line_art(rgb, fg, skip):
            t = selected_thread or outline_thread(rgb, path, threads)
            groups.setdefault(t.hex_color(), (t, []))[1].append(path)
        total = lambda t: t.get_red() + t.get_green() + t.get_blue()
        for t, paths in sorted(groups.values(), key=lambda g: -total(g[0])):
            change(threads.index(t))
            while paths:
                if sewer.pos is None:
                    k, flip = 0, False
                else:
                    _, k, flip = min((np.linalg.norm(p[j] - sewer.pos), k, j == -1)
                                     for k, p in enumerate(paths) for j in (0, -1))
                p = paths.pop(k)
                p = cv2.approxPolyDP((p[::-1] if flip else p).astype(np.float32),
                                     1.2, False).reshape(-1, 2)
                r = _resample(p, RUN_STITCH, closed=False)
                # A base corrida estabiliza o traço; o zig-zag forma o cetim.
                underlay_start = sewer.stitch_count
                sewer.path(r, RUN_STITCH)
                sewer.features["underlay_stitches"] += sewer.stitch_count - underlay_start
                if len(r) < 2:
                    continue
                tangent = np.gradient(r, axis=0)
                tangent /= np.maximum(np.linalg.norm(tangent, axis=1, keepdims=True), 1e-6)
                normal = np.c_[-tangent[:, 1], tangent[:, 0]]
                side = np.where(np.arange(len(r)) % 2, 1, -1)[:, None]
                passes = {"fine": 1, "medium": 3, "thick": 5}.get(outline_width, 3)
                line = r
                for i in range(1, passes):
                    next_pass = r[::-1][1:] if i % 2 else r[1:]
                    line = np.vstack([line, next_pass])
                sewer.path(line, RUN_STITCH)
                sewer.features["underlay_stitches"] += sewer.stitch_count - underlay_start
    if manual_strokes:
        manual_thread = pe.EmbThread()
        manual_thread.set_hex_color(outline_color or "#2b1537")
        sewer.pattern.add_thread(manual_thread)
        sewer.pattern.add_stitch_absolute(pe.COLOR_CHANGE, 0, 0)
        last_manual_point = None
        last_manual_dir = None
        for stroke in manual_strokes:
            if not isinstance(stroke, list) or len(stroke) < 2:
                continue
            points = []
            for point in stroke:
                if not isinstance(point, list) or len(point) < 2:
                    continue
                x = max(0.0, min(1.0, float(point[0]))) * width_cm * 100
                y = max(0.0, min(1.0, float(point[1]))) * height_cm * 100
                points.append(np.array([x, y], float))
            if len(points) < 2:
                continue
            points = np.asarray(points)
            passes = {"fine": 1, "medium": 3, "thick": 5}.get(outline_width, 3)
            line = points
            for i in range(1, passes):
                next_pass = points[::-1][1:] if i % 2 else points[1:]
                line = np.vstack([line, next_pass])
            for point in line:
                sewer.pattern.add_stitch_absolute(pe.STITCH, float(point[0]), float(point[1]))
            last_manual_point = points[-1]
            last_manual_dir = (points[-2], points[-1])
        if last_manual_point is not None:
            sewer.pos = last_manual_point
            sewer.last_dir = last_manual_dir
    sewer.end()
    if sewer.count < 10:
        raise ValueError("Não foi possível gerar pontos. Tente outra ilustração.")
    sewer._add(pe.END, (0, 0))
    sewer.pattern.move_center_to_origin()
    x0, y0, x1, y1 = sewer.pattern.bounds()
    current_width = max(1.0, x1 - x0)
    current_height = max(1.0, y1 - y0)
    scale_x = target_width_mm * PPM / current_width
    scale_y = target_height_mm * PPM / current_height
    for stitch in sewer.pattern.stitches:
        stitch[0] *= scale_x
        stitch[1] *= scale_y
    sewer.features["trims"] = sum(
        1 for stitch in sewer.pattern.stitches
        if (stitch[2] & pe.COMMAND_MASK) == pe.TRIM
    )
    sewer.pattern.generation_features = dict(sewer.features)
    return sewer.pattern


# ---------------------------------------------------------------- prévia
def render(pattern):
    """Render machine stitches as raised thread on a subtle woven fabric."""
    x0, y0, x1, y1 = pattern.bounds()
    width, height = x1 - x0, y1 - y0
    k = min(1.5, 1600 / max(width, height, 1))
    m = 36
    height = max(1, int((y1 - y0) * k) + 2 * m)
    width = max(1, int((x1 - x0) * k) + 2 * m)

    yy, xx = np.indices((height, width), dtype=np.float32)
    grain = (
        2.2 * np.sin((xx + yy * 0.72) * 0.11)
        + 1.5 * np.sin((xx - yy * 0.58) * 0.19)
        + np.random.default_rng(7).normal(0, 1.2, (height, width))
    )
    cloth = np.array([27, 23, 17], dtype=np.float32)
    fabric = np.clip(cloth[None, None, :] + grain[:, :, None], 0, 255).astype(np.uint8)
    canvas = fabric.copy()

    colors = [(t.get_blue(), t.get_green(), t.get_red()) for t in pattern.threadlist]
    idx, prev = 0, None
    for x, y, cmd in pattern.stitches:
        cmd &= pe.COMMAND_MASK
        p = (int(round((x - x0) * k)) + m, int(round((y - y0) * k)) + m)
        if cmd == pe.COLOR_CHANGE:
            idx, prev = idx + 1, None
        elif cmd == pe.STITCH:
            if prev:
                color = np.asarray(colors[min(idx, len(colors) - 1)], dtype=np.float32)
                direction = np.asarray(p, dtype=np.float32) - np.asarray(prev, dtype=np.float32)
                length = float(np.linalg.norm(direction))
                if length > 0:
                    normal = np.array([-direction[1], direction[0]], dtype=np.float32) / length
                    offset = tuple(np.rint(normal * 0.85).astype(int))
                    highlight_start = (prev[0] + offset[0], prev[1] + offset[1])
                    highlight_end = (p[0] + offset[0], p[1] + offset[1])
                else:
                    highlight_start, highlight_end = prev, p

                shadow = tuple(int(channel) for channel in np.clip(color * 0.43, 0, 255))
                thread = tuple(int(channel) for channel in np.clip(color * 0.72 + 64, 0, 255))
                glint = tuple(int(channel) for channel in np.clip(color * 0.45 + 145, 0, 255))
                cv2.line(canvas, prev, p, shadow, max(4, int(4.8 * k)), cv2.LINE_AA)
                cv2.line(canvas, prev, p, thread, max(2, int(2.9 * k)), cv2.LINE_AA)
                cv2.line(canvas, highlight_start, highlight_end, glint,
                         max(1, int(0.8 * k)), cv2.LINE_AA)
            prev = p
        elif cmd == pe.JUMP:
            prev = p
        else:
            prev = None

    max_preview = 1400
    if max(height, width) > max_preview:
        scale = max_preview / max(height, width)
        canvas = cv2.resize(
            canvas,
            (max(1, int(width * scale)), max(1, int(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    return cv2.imencode(".png", canvas, [cv2.IMWRITE_PNG_COMPRESSION, 6])[1].tobytes()


def summary(pattern):
    x0, y0, x1, y1 = pattern.bounds()
    kinds = [s[2] & pe.COMMAND_MASK for s in pattern.stitches]
    stitches = kinds.count(pe.STITCH)
    trims = kinds.count(pe.TRIM)
    return {
        "stitches": stitches,
        "trims": trims,
        "width_mm": round((x1 - x0) / 10, 1),
        "height_mm": round((y1 - y0) / 10, 1),
        "minutes": max(1, round(stitches / 450 + len(pattern.threadlist))),
        "features": getattr(pattern, "generation_features", {
            "underlay_stitches": 0,
            "satin_stitches": 0,
            "pull_compensated_regions": 0,
            "tie_off_stitches": 0,
            "trims": trims,
        }),
        "threads": [{"name": t.description,
                     "hex": "#%02x%02x%02x" % (t.get_red(), t.get_green(), t.get_blue())}
                    for t in pattern.threadlist],
    }
