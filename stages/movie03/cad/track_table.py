"""Трекер кромки стола: длинная светлая кромка, колеблющаяся по вертикали.

Вход:  calib.json, видео
Выход: table.csv (frame, t, y, strength, valid, interpolated)
"""
import json
import os
import sys

import numpy as np

from common import Video, edge_subpix, hampel, row_edge_score, write_csv

HERE = os.path.dirname(os.path.abspath(__file__))
STAGE = os.path.dirname(HERE)


def track(video, calib, t0, t1):
    polarity = int(calib.get('table_polarity', 1))
    h = video.height
    rows = []
    prev = float(calib['table_edge_y'])
    half = 80
    lo, hi = int(0.20 * h), int(0.95 * h)
    for i, t, g in video.frames(t0, t1, 1):
        score, d, coh = row_edge_score(g, polarity)
        a = max(lo, int(round(prev)) - half)
        b = min(hi, int(round(prev)) + half)
        k = a + int(np.argmax(score[a:b]))
        strength = float(score[k])
        y = k + (edge_subpix(d, k) - k)
        if strength < 3.0 or abs(y - prev) > 35.0:
            y = np.nan
        else:
            prev = y
        rows.append(dict(frame=i, t=round(t, 5), y=float(y) if np.isfinite(y) else '',
                         strength=round(strength, 2)))
    return rows


def clean(rows):
    y = np.array([float(r['y']) if r['y'] != '' else np.nan for r in rows])
    n = len(y)
    valid = np.isfinite(y)
    # выбросы: сравнение с локальным линейным прогнозом по соседям
    bad = np.zeros(n, bool)
    for i in range(n):
        if not valid[i]:
            continue
        idx = [k for k in range(max(0, i - 3), min(n, i + 4)) if k != i and valid[k]]
        if len(idx) < 3:
            continue
        A = np.vstack([idx, np.ones(len(idx))]).T
        coef, _, _, _ = np.linalg.lstsq(A, y[idx], rcond=None)
        if abs(y[i] - (coef[0] * i + coef[1])) > 10.0:
            bad[i] = True
    y[bad] = np.nan
    valid = np.isfinite(y)
    # заполнение коротких провалов
    interp = np.zeros(n, bool)
    i = 0
    while i < n:
        if valid[i]:
            i += 1
            continue
        j = i
        while j < n and not valid[j]:
            j += 1
        if i > 0 and j < n and (j - i) <= 4:
            for k in range(i, j):
                y[k] = np.interp(k, [i - 1, j], [y[i - 1], y[j]])
                interp[k] = True
            valid[i:j] = True
        i = j
    y = hampel(y, 1)
    return y, valid, interp


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('video')
    ap.add_argument('calib', nargs='?', default=os.path.join(HERE, 'calib.json'))
    ap.add_argument('--t0', type=float, default=None)
    ap.add_argument('--t1', type=float, default=None)
    ap.add_argument('--out', default=os.path.join(HERE, 'table.csv'))
    args = ap.parse_args()
    calib = json.load(open(args.calib))
    video = Video(args.video)
    t0 = calib['t0'] if args.t0 is None else args.t0
    t1 = calib['t1'] if args.t1 is None else args.t1
    rows = track(video, calib, t0, t1)
    y, valid, interp = clean(rows)
    for k, r in enumerate(rows):
        r['y'] = round(float(y[k]), 3) if np.isfinite(y[k]) else ''
        r['valid'] = int(bool(valid[k]))
        r['interpolated'] = int(bool(interp[k]))
    write_csv(args.out, rows)
    print(f'кадров {len(rows)}, валидных {int(valid.sum())}, '
          f'интерполировано {int(interp.sum())}, y {np.nanmin(y):.1f}..{np.nanmax(y):.1f} px')
    print('записано', args.out)


if __name__ == '__main__':
    main()
