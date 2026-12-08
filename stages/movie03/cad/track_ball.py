"""Универсальный трекер чёрного шарика (глобальный DP по траектории).

Приор: шарик — гладкий чёрный диск Ø10 мм, летающий в узком коридоре
над столом.  Позиция измеряется как ЦЕНТР видимого тёмного пятна:
верхняя точка пятна + радиус (устойчиво, когда низ шарика закрыт
кромкой платформы).

Алгоритм:
  1) в каждом кадре собираются кандидаты «тёмный диск» (несколько
     радиусов) в коридоре у кромки стола;
  2) глобальная динамическая программа ищет траекторию u(t) (высота
     центра над кромкой) с максимальным откликом и минимальным
     ускорением; штраф за «вечное сидение у стола» отсекает ложный
     диск «тёмная накладка + светлая кромка»;
  3) кадры у траектории получают статус visible, остальные — predicted;
  4) позиция центра — из верхней точки пятна (устойчиво к перекрытию
     низу платформой).

Вход:  calib.json, table.csv, видео
Выход: ball.csv (frame, t, x, y_center, r, score, top, area, valid, source)
"""
import argparse
import csv
import json
import os

import cv2
import numpy as np

from common import Video, dark_disc_score, blob_at, write_csv

HERE = os.path.dirname(os.path.abspath(__file__))
U_MAX = 200
V_MAX = 24


def raw_stats(g, cx, cy, r):
    h, w = g.shape
    rr = int(np.ceil(1.7 * r))
    x0, x1 = int(cx) - rr, int(cx) + rr + 1
    y0, y1 = int(cy) - rr, int(cy) + rr + 1
    if x0 < 0 or y0 < 0 or x1 > w or y1 > h:
        return None, None
    yy, xx = np.mgrid[y0:y1, x0:x1]
    d = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
    inner = g[y0:y1, x0:x1][d <= 0.8 * r]
    ann = g[y0:y1, x0:x1][(d >= 1.2 * r) & (d <= 1.6 * r)]
    if len(inner) < 8 or len(ann) < 20:
        return None, None
    return float(inner.mean()), float(ann.mean())


def candidates(g, e, x0, r, topk=6):
    h, w = g.shape
    y0 = max(0, int(e - U_MAX))
    y1 = min(h, int(e + 16))
    xa = max(0, int(x0 - r - 14))
    xb = min(w, int(x0 + r + 14))
    if y1 - y0 < 16 or xb - xa < 16:
        return []
    band = g[y0:y1, xa:xb]
    radii = sorted({max(5, r - 2), r, r + 2})
    raw = []
    for rr in radii:
        R = int(np.ceil(1.7 * rr))
        if band.shape[0] < 2 * R + 2 or band.shape[1] < 2 * R + 2:
            continue
        sc = dark_disc_score(band, rr)
        tmp = sc.copy()
        for _ in range(3):
            _, mx, _, ml = cv2.minMaxLoc(tmp)
            if mx <= 1.0:
                break
            raw.append((float(mx), ml[0] + xa + R, ml[1] + y0 + R, rr))
            yl = max(0, ml[1] - rr)
            yh = min(tmp.shape[0], ml[1] + rr + 1)
            xl = max(0, ml[0] - rr)
            xh = min(tmp.shape[1], ml[0] + rr + 1)
            tmp[yl:yh, xl:xh] = -1e9
    raw.sort(reverse=True)
    out = []
    for sc, cx, cy, rr in raw:
        if all(abs(cx - o[1]) > max(rr, o[3]) or abs(cy - o[2]) > max(rr, o[3]) for o in out):
            out.append((sc, cx, cy, rr))
        if len(out) >= topk:
            break
    res = []
    for sc, cx, cy, rr in out:
        inner, ann = raw_stats(g, cx, cy, rr)
        cand = dict(score=float(sc), x=float(cx), y=float(cy), r=int(rr),
                    top=None, area=None, thr=None, contrast=None, present=0,
                    blob_w=None, blob_h=None, mode='disc', u=None)
        if inner is not None:
            contrast = ann - inner
            thr = 0.5 * (inner + ann)
            cand['contrast'] = float(contrast)
            cand['thr'] = float(thr)
            bl = blob_at(g, cx, cy, rr, thr)
            if bl is not None:
                cand['top'] = bl['top']
                cand['area'] = bl['area']
                cand['blob_w'] = bl['width']
                cand['blob_h'] = bl['height']
                # полный шар: пятно высотой ~2r — берём центр дискового шаблона
                full = (bl['height'] >= 1.6 * rr and bl['width'] <= 2.8 * rr
                        and bl['area'] >= 0.45 * np.pi * rr * rr)
                # «шапка»: низ перекрыт — центр = верх пятна + радиус
                cap = (bl['height'] < 1.9 * rr and bl['width'] <= 3.0 * rr
                       and bl['area'] >= 0.12 * np.pi * rr * rr)
                if full:
                    cand['y'] = bl['cy']
                    cand['x'] = bl['cx']
                    cand['mode'] = 'full'
                elif cap:
                    cand['y'] = bl['top'] + r
                    cand['x'] = bl['cx']
                    cand['mode'] = 'cap'
                u = e - cand['y']
                cand['u'] = float(u)
                # физический предел: центр шарика не может быть ближе к
                # кромке, чем ~радиус (ложный диск накладки отсекается)
                if u >= 2.0 * rr and contrast >= 15.0:
                    cand['present'] = 1
        res.append(cand)
    return res


def dp_track(cands, e, r, thr, u_max=U_MAX, v_max=V_MAX):
    """Глобальная траектория u = e - y (высота центра над кромкой).

    Состояние (u, v), переход u' = u + v', v' = v + a; штраф lambda*|a|.
    Штраф за низкое положение отсекает ложный диск у кромки.
    """
    n = len(cands)
    nu = u_max + 1
    nv = 2 * v_max + 1
    E = np.zeros((n, nu), np.float32)
    for k, cs in enumerate(cands):
        for c in cs:
            if not c.get('present'):
                continue
            if c['score'] < thr[k]:
                continue
            u = e[k] - c['y']
            if not (0 <= u <= u_max):
                continue
            s = float(min(c['score'], 140.0))
            # контакт (u < 15) возможен, но короток: слабый вклад и штраф.
            # это отсекает ложный диск «тёмная накладка над кромкой»,
            # который присутствует в каждом кадре на постоянной высоте.
            if u < 15.0:
                s = 0.6 * s - 3.0
            for du, w in ((-2, 0.3), (-1, 0.7), (0, 1.0), (1, 0.7), (2, 0.3)):
                ui = int(round(u)) + du
                if 0 <= ui <= u_max:
                    E[k, ui] = max(E[k, ui], s * w)
    lam = 0.4
    NEG = np.float32(-1e8)
    dp = np.repeat(E[0][:, None], nv, axis=1).astype(np.float32)
    back = np.zeros((n, nu, nv), np.int8)
    uu = np.arange(nu, dtype=np.int32)[:, None]
    vv = (np.arange(nv, dtype=np.int32) - v_max)[None, :]
    ACC = (-6, -4, -3, -2, -1, 0, 1, 2, 3, 4, 6)
    for k in range(1, n):
        new = np.full((nu, nv), NEG, np.float32)
        ba = np.zeros((nu, nv), np.int8)
        for a in ACC:
            tu = uu + vv + a
            tv = np.broadcast_to(vv + a, (nu, nv))
            ok = (tu >= 0) & (tu < nu) & (tv >= -v_max) & (tv <= v_max)
            target = np.full((nu, nv), NEG, np.float32)
            vals = dp + lam * min(abs(a), 2) + 0.15 * max(0, abs(a) - 2)
            target[tu[ok], tv[ok] + v_max] = vals[ok]
            better = target > new
            new[better] = target[better]
            ba[better] = a
        new += E[k][:, None]
        dp = new
        back[k] = ba
    flat = int(np.argmax(dp))
    u_idx = flat // nv
    v_idx = flat % nv - v_max
    us = np.zeros(n, np.int32)
    us[n - 1] = u_idx
    for k in range(n - 1, 0, -1):
        a = int(back[k, u_idx, v_idx + v_max])
        u_prev = u_idx - v_idx
        v_prev = v_idx - a
        u_idx = int(np.clip(u_prev, 0, nu - 1))
        v_idx = int(np.clip(v_prev, -v_max, v_max))
        us[k - 1] = u_idx
    return us.astype(float)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('video')
    ap.add_argument('calib', nargs='?', default=os.path.join(HERE, 'calib.json'))
    ap.add_argument('table', nargs='?', default=os.path.join(HERE, 'table.csv'))
    ap.add_argument('--out', default=os.path.join(HERE, 'ball.csv'))
    args = ap.parse_args()

    calib = json.load(open(args.calib))
    table = list(csv.DictReader(open(args.table)))
    t = np.array([float(r['t']) for r in table])
    e = np.array([float(r['y']) if r['y'] else np.nan for r in table])
    if np.isnan(e).any():
        good = np.where(np.isfinite(e))[0]
        e = np.interp(np.arange(len(e)), good, e[good])
    x0 = int(calib['ball_x'])
    r0 = int(calib['ball_r_px'])
    video = Video(args.video)
    n = len(table)
    frame_ids = [int(r['frame']) for r in table]

    all_cands = []
    scores_max = []
    for i, fid in enumerate(frame_ids):
        g = video.read(fid)
        if g is None:
            all_cands.append([])
            scores_max.append(0.0)
            continue
        cs = candidates(g, e[i], x0, r0)
        all_cands.append(cs)
        scores_max.append(max([c['score'] for c in cs], default=0.0))
        if (i + 1) % 100 == 0:
            print(f'  кадр {i + 1}/{n}', flush=True)
    scores_max = np.array(scores_max)
    thr_level = max(6.0, float(np.percentile(scores_max, 70)) * 0.35)
    thr = np.full(n, thr_level)
    print(f'порог отклика: {thr_level:.1f} (p70={np.percentile(scores_max, 70):.1f})')

    us = dp_track(all_cands, e, r0, thr)
    print(f'DP-траектория: высота над кромкой {us.min():.0f}..{us.max():.0f} px, '
          f'медиана {np.median(us):.0f} px')

    # привязка кадров к подтверждённым измерениям шарика
    rows = []
    meas = [None] * n
    vis = np.zeros(n, bool)
    for k in range(n):
        cs = [c for c in all_cands[k] if c.get('present') and c['score'] >= thr[k]]
        best = None
        if cs:
            near = [c for c in cs if abs((e[k] - c['y']) - us[k]) <= max(r0 + 10, 18)]
            if near:
                best = max(near, key=lambda c: c['score'])
        if best is not None:
            meas[k] = best
            vis[k] = True
        if (k + 1) % 100 == 0:
            print(f'  привязка {k + 1}/{n}', flush=True)
    # короткие (<3 кадров) видимые серии — ложные засветки, убираем
    k = 0
    while k < n:
        if not vis[k]:
            k += 1
            continue
        j = k
        while j < n and vis[j]:
            j += 1
        if j - k < 3:
            left_d = (k - int(np.max(np.where(vis[:k])[0]))) if vis[:k].any() else 10 ** 6
            right_d = (int(np.min(np.where(vis[j:])[0]) + j) - j) if vis[j:].any() else 10 ** 6
            if left_d > 5 and right_d > 5:
                for q in range(k, j):
                    vis[q] = False
                    meas[q] = None
        k = j
    first = int(np.argmax(vis)) if vis.any() else -1
    last = int(len(vis) - 1 - np.argmax(vis[::-1])) if vis.any() else -1
    print(f'шарик подтверждён: кадры {first}..{last} '
          f'({(last - first + 1) / video.fps:.2f} с из {n / video.fps:.2f})')

    # координаты видимых кадров; пропуски — локальная интерполяция по видимым
    y_raw = np.array([meas[k]['y'] if vis[k] else np.nan for k in range(n)], float)
    x_raw = np.array([meas[k]['x'] if vis[k] else np.nan for k in range(n)], float)
    y_fill = y_raw.copy()
    x_fill = x_raw.copy()
    interp = np.zeros(n, bool)
    MAX_FILL = 20
    i = 0
    while i < n:
        if vis[i]:
            i += 1
            continue
        j = i
        while j < n and not vis[j]:
            j += 1
        if i > 0 and j < n and (j - i) <= MAX_FILL:
            left = [k for k in range(max(0, i - 5), i) if vis[k]][-4:]
            right = [k for k in range(j, min(n, j + 6)) if vis[k]][:4]
            idx = np.array(left + right, dtype=int)
            if len(idx) >= 3:
                tt = np.arange(len(y_raw), dtype=float)
                A = np.vstack([tt[idx] ** 2, tt[idx], np.ones(len(idx))]).T
                try:
                    cy, _, _, _ = np.linalg.lstsq(A, y_raw[idx], rcond=None)
                    Ax = np.vstack([tt[idx], np.ones(len(idx))]).T
                    cx, _, _, _ = np.linalg.lstsq(Ax, x_raw[idx], rcond=None)
                    for k in range(i, j):
                        y_fill[k] = cy[0] * k * k + cy[1] * k + cy[2]
                        x_fill[k] = cx[0] * k + cx[1]
                    interp[i:j] = True
                except np.linalg.LinAlgError:
                    pass
            elif i > 0 and j < n:
                for k in range(i, j):
                    y_fill[k] = np.interp(k, [i - 1, j], [y_raw[i - 1], y_raw[j]])
                    x_fill[k] = np.interp(k, [i - 1, j], [x_raw[i - 1], x_raw[j]])
                interp[i:j] = True
        i = j

    # короткие провалы на границах (до первого / после последнего видимого):
    # экстраполяция по ближайшим видимым, только если провал <= 6 кадров
    def _edge_fill(i0, i1, first_idx, last_idx):
        cnt = i1 - i0
        if cnt <= 0 or cnt > 6:
            return
        if i0 == 0 and last_idx >= 0:
            idx = np.array([k for k in range(0, min(n, last_idx + 5)) if vis[k]][:5], dtype=int)
            if len(idx) >= 2:
                tt = np.arange(n, dtype=float)
                A = np.vstack([tt[idx], np.ones(len(idx))]).T
                cy, _, _, _ = np.linalg.lstsq(A, y_raw[idx], rcond=None)
                cx, _, _, _ = np.linalg.lstsq(A, x_raw[idx], rcond=None)
                for k in range(i0, i1):
                    y_fill[k] = cy[0] * k + cy[1]
                    x_fill[k] = cx[0] * k + cx[1]
                    interp[k] = True
        elif i1 == n and first_idx >= 0:
            idx = np.array([k for k in range(max(0, first_idx - 4), n) if vis[k]][-5:], dtype=int)
            if len(idx) >= 2:
                tt = np.arange(n, dtype=float)
                A = np.vstack([tt[idx], np.ones(len(idx))]).T
                cy, _, _, _ = np.linalg.lstsq(A, y_raw[idx], rcond=None)
                cx, _, _, _ = np.linalg.lstsq(A, x_raw[idx], rcond=None)
                for k in range(i0, i1):
                    y_fill[k] = cy[0] * k + cy[1]
                    x_fill[k] = cx[0] * k + cx[1]
                    interp[k] = True
    if vis.any():
        first_vis = int(np.argmax(vis))
        last_vis = int(len(vis) - 1 - np.argmax(vis[::-1]))
        _edge_fill(0, first_vis, first_vis, last_vis)
        _edge_fill(last_vis + 1, n, first_vis, last_vis)

    for k in range(n):
        if vis[k]:
            c = meas[k]
            source = 'visible'
            valid = 1
            x, yr, rr = c['x'], c['y'], c['r']
            score = c['score']
            top = c['top'] if c['top'] is not None else ''
            area = c['area'] if c['area'] is not None else ''
            contrast = c['contrast'] if c['contrast'] is not None else ''
        elif interp[k]:
            source = 'interp'
            valid = 1
            x, yr, rr = x_fill[k], y_fill[k], r0
            score = ''
            top = ''
            area = ''
            contrast = ''
        else:
            source = 'absent'
            valid = 0
            x, yr, rr = np.nan, np.nan, r0
            score = ''
            top = ''
            area = ''
            contrast = ''
        rows.append(dict(frame=frame_ids[k], t=round(float(t[k]), 5),
                         x=round(float(x), 2) if np.isfinite(x) else '',
                         y_center=round(float(yr), 3) if np.isfinite(yr) else '',
                         r=int(rr),
                         score=(round(float(score), 2) if score != '' else ''),
                         top=(round(float(top), 2) if top != '' else ''),
                         area=(int(area) if area != '' else ''),
                         contrast=(round(float(contrast), 1) if contrast != '' else ''),
                         valid=int(valid), source=source))
    write_csv(args.out, rows)
    nv = int(sum(1 for r in rows if r['valid']))
    print(f'кадров {n}, видимых {nv}, интерполировано '
          f"{sum(1 for r in rows if r['source'] == 'interp')}, "
          f"отсутствует {sum(1 for r in rows if r['source'] == 'absent')}")
    print('записано', args.out)


if __name__ == '__main__':
    main()
