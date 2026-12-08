"""Общие примитивы универсального трекинга вибростола с шариком.

Приоры установки (не привязаны к конкретному видео):
  * шарик чёрный, Ø10 мм, катится/прыгает по накладке стола;
  * накладка стола чёрная, передняя кромка светлая (алюминий) и
    колеблется вертикально;
  * шарик движется в узком вертикальном коридоре (трубка);
  * камера может слегка дрейфовать (съёмка с рук).
"""
import os
import cv2
import numpy as np


class Video:
    def __init__(self, path):
        self.path = path
        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            raise RuntimeError(f'не открывается видео: {path}')
        self.fps = float(cap.get(cv2.CAP_PROP_FPS)) or 30.0
        self.width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        self.height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        self.n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        self.duration = self.n / self.fps
        cap.release()

    def frames(self, t0=0.0, t1=None, step=1):
        cap = cv2.VideoCapture(self.path)
        i0 = int(round(t0 * self.fps))
        i1 = self.n if t1 is None else min(self.n, int(round(t1 * self.fps)))
        i = i0
        while i < i1:
            cap.set(cv2.CAP_PROP_POS_FRAMES, i)
            ok, im = cap.read()
            if not ok:
                break
            yield i, i / self.fps, cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
            i += step
        cap.release()

    def read(self, frame_index):
        cap = cv2.VideoCapture(self.path)
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(frame_index))
        ok, im = cap.read()
        cap.release()
        if not ok:
            return None
        return cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)


# ---------------------------------------------------------------- кромка стола

def edge_subpix(prof, k):
    """Субпиксельный экстремум по трём точкам вокруг k (парабола)."""
    if k <= 0 or k >= len(prof) - 1:
        return float(k)
    a, b, c = float(prof[k - 1]), float(prof[k]), float(prof[k + 1])
    den = a - 2 * b + c
    if abs(den) < 1e-9:
        return float(k)
    return float(k) + float(np.clip(0.5 * (a - c) / den, -1.0, 1.0))


def row_edge_score(img, polarity=+1):
    """Профиль счёта горизонтальной ступени по строкам.

    Счёт = сила градиента * горизонтальная когерентность².
    Длинные кромки (стол) выигрывают у коротких (руки, блики).
    Возвращает (score, d, coh).
    """
    gy = cv2.Sobel(img.astype(np.float32), cv2.CV_32F, 0, 1, ksize=3)
    if polarity < 0:
        gy = -gy
    w = img.shape[1]
    x0, x1 = int(0.08 * w), int(0.92 * w)
    roi = gy[:, x0:x1]
    d = roi.mean(axis=1)
    pos = np.clip(d, 0, None)
    coh = (roi > 0.25 * np.maximum(d, 1e-3)[:, None]).mean(axis=1)
    return pos * np.clip(coh, 0, 1) ** 2, d, coh


def table_edge(img, y_lo=None, y_hi=None, x_lo=None, x_hi=None):
    """Y светлой кромки стола: максимум положительного градиента строк.

    Светлая (алюминиевая) кромка стола — самая сильная горизонтальная
    ступень «тёмное -> светлое» в нижней половине кадра.  Возвращает
    (y_sub, strength, y_int).
    """
    h, w = img.shape
    y_lo = int(0.25 * h) if y_lo is None else y_lo
    y_hi = int(0.95 * h) if y_hi is None else y_hi
    x_lo = int(0.10 * w) if x_lo is None else x_lo
    x_hi = int(0.90 * w) if x_hi is None else x_hi
    prof = img[y_lo:y_hi, x_lo:x_hi].astype(np.float32).mean(axis=1)
    prof = np.convolve(prof, np.ones(3) / 3.0, 'same')
    d = np.diff(prof)
    if len(d) < 5:
        return None
    k = int(np.argmax(d[3:-3])) + 3
    y = edge_subpix(d, k)
    return float(y_lo + k + 0.5 + y), float(d[k]), int(y_lo + k + 0.5)


# ------------------------------------------------------------------- движение

def phase_drift(ref, img, win):
    """Глобальный сдвиг кадра относительно ref по фазовой корреляции."""
    x0, y0, x1, y1 = win
    a = ref[y0:y1, x0:x1].astype(np.float32)
    b = img[y0:y1, x0:x1].astype(np.float32)
    a = (a - a.mean()) / (a.std() + 1e-6)
    b = (b - b.mean()) / (b.std() + 1e-6)
    (dx, dy), resp = cv2.phaseCorrelate(a, b)
    return float(dx), float(dy), float(resp)


# ------------------------------------------------------------------ маскировка

def disc_kernels(r):
    """Нормированные ядра «диск» и «кольцо» для matchTemplate."""
    rr = int(np.ceil(1.7 * r))
    yy, xx = np.mgrid[-rr:rr + 1, -rr:rr + 1]
    d = np.sqrt(xx * xx + yy * yy)
    kd = (d <= 0.8 * r).astype(np.float32)
    kd /= kd.sum()
    ka = ((d >= 1.2 * r) & (d <= 1.6 * r)).astype(np.float32)
    ka /= ka.sum()
    return kd, ka


def dark_disc_score(gray, r):
    """Карта отклика «тёмный гладкий диск на светлом фоне».

    score = среднее кольцо - среднее диск - 0.6 * std(диск).
    Работает по сырой яркости, поэтому инвариантен к фону.
    """
    g = gray.astype(np.float32)
    kd, ka = disc_kernels(r)
    inner = cv2.matchTemplate(g, kd, cv2.TM_CCORR)
    ann = cv2.matchTemplate(g, ka, cv2.TM_CCORR)
    std = np.sqrt(np.maximum(cv2.matchTemplate(g * g, kd, cv2.TM_CCORR) - inner * inner, 0))
    return ann - inner - 0.6 * std


def top_of_blob(gray, cx, cy, r, thr):
    """Верхняя точка тёмного пятна, содержащего (cx, cy).

    Нужна, чтобы центр шарика не смещался вверх, когда низ шарика
    прикрыт платформой: центр = верх + радиус.
    """
    h, w = gray.shape
    x0 = max(0, int(cx - 0.9 * r))
    x1 = min(w, int(cx + 0.9 * r) + 1)
    y0 = max(0, int(cy - 1.4 * r))
    y1 = min(h, int(cy + 1.4 * r) + 1)
    if x1 - x0 < 3 or y1 - y0 < 3:
        return None
    m = (gray[y0:y1, x0:x1] < thr).astype(np.uint8)
    n, lab, _, _ = cv2.connectedComponentsWithStats(m, 8)
    if n <= 1:
        return None
    lx = int(round(cx)) - x0
    ly = int(round(cy)) - y0
    if not (0 <= lx < m.shape[1] and 0 <= ly < m.shape[0]):
        return None
    k = lab[ly, lx]
    if k == 0:
        # ближайшая компонента к центру
        best, bd = 0, 1e9
        ys, xs = np.where(m > 0)
        if len(xs) == 0:
            return None
        dd = (xs - lx) ** 2 + (ys - ly) ** 2
        j = int(np.argmin(dd))
        k = lab[ys[j], xs[j]]
    sel = lab == k
    ys, xs = np.where(sel)
    if len(xs) < 6:
        return None
    return float(xs.mean() + x0), float(ys.min() + y0), float(xs.max() + x0), float(ys.max() + y0), int(sel.sum())


def blob_at(gray, cx, cy, r, thr, wx=3.0, wy=1.9):
    """Тёмное пятно в ШИРОКОМ окне — проверка формы/присутствия шарика.

    Возвращает статистику компоненты, содержащей (cx, cy):
    top, bottom, left, right, width, height, area, cx, cy.  Шарик даёт
    компактную компоненту ~2r; тёмная полоса накладки — широкую, поэтому
    width/height отсекают ложный «диск» у кромки стола.
    """
    h, w = gray.shape
    x0 = max(0, int(cx - wx * r))
    x1 = min(w, int(cx + wx * r) + 1)
    y0 = max(0, int(cy - wy * r))
    y1 = min(h, int(cy + wy * r) + 1)
    if x1 - x0 < 5 or y1 - y0 < 5:
        return None
    m = (gray[y0:y1, x0:x1] < thr).astype(np.uint8)
    n, lab, st, cent = cv2.connectedComponentsWithStats(m, 8)
    if n <= 1:
        return None
    lx = int(round(cx)) - x0
    ly = int(round(cy)) - y0
    lx = min(max(lx, 0), m.shape[1] - 1)
    ly = min(max(ly, 0), m.shape[0] - 1)
    k = int(lab[ly, lx])
    if k == 0:
        ys, xs = np.where(m > 0)
        if len(xs) == 0:
            return None
        j = int(np.argmin((xs - lx) ** 2 + (ys - ly) ** 2))
        k = int(lab[ys[j], xs[j]])
    sel = lab == k
    ys, xs = np.where(sel)
    if len(xs) < 6:
        return None
    return dict(top=float(ys.min() + y0), bottom=float(ys.max() + y0),
                left=float(xs.min() + x0), right=float(xs.max() + x0),
                width=float(xs.max() - xs.min() + 1),
                height=float(ys.max() - ys.min() + 1),
                area=int(sel.sum()),
                cx=float(xs.mean() + x0), cy=float(ys.mean() + y0))


# ------------------------------------------------------------------- утилиты

def hampel(y, k=2):
    """Медианный фильтр, устойчивый к NaN (окна без данных пропускаются)."""
    out = np.array(y, dtype=float)
    for i in range(len(y)):
        a = max(0, i - k)
        b = min(len(y), i + k + 1)
        w = out[a:b]
        w = w[np.isfinite(w)]
        if len(w):
            out[i] = np.median(w)
    return out


def fill_short(y, valid, maxgap=4):
    """Линейное заполнение коротких провалов; возвращает (y, filled)."""
    out = np.array(y, dtype=float)
    filled = np.zeros(len(y), bool)
    i = 0
    while i < len(out):
        if valid[i]:
            i += 1
            continue
        j = i
        while j < len(out) and not valid[j]:
            j += 1
        if i > 0 and j < len(out) and (j - i) <= maxgap:
            for k in range(i, j):
                out[k] = np.interp(k, [i - 1, j], [out[i - 1], out[j]])
                filled[k] = True
        i = j
    return out, filled


def sg_series(y, valid, window=9, order=3, breaks=()):
    """Savitzky-Golay: (сглаженное значение, 1-я, 2-я производные)."""
    n = len(y)
    sm = np.full(n, np.nan)
    d1 = np.full(n, np.nan)
    d2 = np.full(n, np.nan)
    brk = set(int(b) for b in breaks)
    idx = np.where(valid)[0]
    segs, cur = [], []
    for i in idx:
        if cur and (i != cur[-1] + 1 or i in brk or cur[-1] in brk):
            segs.append(np.array(cur))
            cur = []
        cur.append(i)
    if cur:
        segs.append(np.array(cur))
    for seg in segs:
        if len(seg) < order + 2:
            continue
        w = min(window, len(seg) if len(seg) % 2 == 1 else len(seg) - 1)
        w = max(w, order + 1 if (order + 1) % 2 == 1 else order + 2)
        if w % 2 == 0:
            w += 1
        half = w // 2
        for i in seg:
            sel = seg[np.abs(seg - i) <= half]
            if len(sel) < order + 1:
                sel = seg
            t = (sel - i).astype(float)
            A = np.vander(t, order + 1, increasing=True)
            try:
                coef, _, _, _ = np.linalg.lstsq(A, y[sel], rcond=None)
            except np.linalg.LinAlgError:
                continue
            sm[i] = coef[0]
            d1[i] = coef[1]
            d2[i] = 2.0 * coef[2]
    return sm, d1, d2


def write_csv(path, rows, fields=None):
    import csv as _csv
    if not rows:
        with open(path, 'w') as f:
            f.write('')
        return
    fields = fields or list(rows[0].keys())
    with open(path, 'w', newline='') as f:
        w = _csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def read_csv(path):
    import csv as _csv
    with open(path) as f:
        return list(_csv.DictReader(f))
