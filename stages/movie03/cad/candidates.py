"""Лист кандидатов коридора шарика.

Автокалибровка предлагает несколько кластеров «тёмный диск, подвижный
относительно стола».  Скрипт строит для каждого кандидата сырую
траекторию (высота над кромкой стола от времени) и контактный лист
кадров, чтобы человек мог выбрать правильный трек.  Один проход по видео.

Выход:
  fig/candidates_<tag>.svg  — траектории кандидатов (кто прыгает = шарик)
  pic/candidates_<tag>.png  — график (растр)
  pic/candidates_<tag>_frames.png — кадры с наложенным кругом кандидата

Выбор фиксируется:  python3 choose_candidate.py calib_<tag>.json --index N
"""
import argparse
import json
import os

import cv2
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

from common import Video, dark_disc_score, row_edge_score

HERE = os.path.dirname(os.path.abspath(__file__))
STAGE = os.path.dirname(HERE)
FIG = os.path.join(STAGE, 'fig')
PIC = os.path.join(STAGE, 'pic')
for p in (FIG, PIC):
    os.makedirs(p, exist_ok=True)


def disc_at(g, x, r, e, u_max=280):
    h, w = g.shape
    y0 = max(0, int(e - u_max))
    y1 = min(h, int(e + 16))
    xa = max(0, int(x - 2 * r - 16))
    xb = min(w, int(x + 2 * r + 16))
    if y1 - y0 < 20 or xb - xa < 20:
        return None
    sc = dark_disc_score(g[y0:y1, xa:xb], r)
    _, mx, _, ml = cv2.minMaxLoc(sc)
    R = int(np.ceil(1.7 * r))
    return e - (ml[1] + y0 + R), ml[0] + xa + R, float(mx)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('video')
    ap.add_argument('calib')
    ap.add_argument('--tag', required=True)
    ap.add_argument('--t0', type=float, default=None)
    ap.add_argument('--t1', type=float, default=None)
    ap.add_argument('--step', type=int, default=3)
    ap.add_argument('--max-candidates', type=int, default=6)
    args = ap.parse_args()
    calib = json.load(open(args.calib))
    t0 = calib['t0'] if args.t0 is None else args.t0
    t1 = calib['t1'] if args.t1 is None else args.t1
    video = Video(args.video)

    cand = []
    for c in calib.get('corridor_candidates', []):
        cand.append(dict(x=int(round(c['x'])), r=int(c['r']),
                         quality=c.get('quality'), coverage=c.get('coverage'),
                         score=c.get('score')))
    cand.append(dict(x=int(calib['ball_x']), r=int(calib['ball_r_px']),
                     quality=None, coverage=None, score=None, current=True))
    uniq = []
    for c in cand:
        if not any(abs(c['x'] - u['x']) <= 3 and abs(c['r'] - u['r']) <= 2 for u in uniq):
            uniq.append(c)
    cand = uniq[:args.max_candidates]

    polarity = int(calib.get('table_polarity', 1))
    prev = float(calib['table_edge_y'])
    tr = [dict(t=[], h=[], x=[], s=[]) for _ in cand]
    edges = []
    for i, t, g in video.frames(t0, t1, args.step):
        sc, d, coh = row_edge_score(g, polarity)
        a = max(0, int(prev) - 80)
        b = min(video.height, int(prev) + 80)
        k = a + int(np.argmax(sc[a:b]))
        if sc[k] >= 3.0 and abs(k - prev) <= 35.0:
            prev = float(k)
        edges.append((i, t, prev))
        for j, c in enumerate(cand):
            got = disc_at(g, c['x'], c['r'], prev)
            if got is None:
                continue
            h, xx, mx = got
            tr[j]['t'].append(t)
            tr[j]['h'].append(h)
            tr[j]['x'].append(xx)
            tr[j]['s'].append(mx)
    for j, c in enumerate(cand):
        d = tr[j]
        for key in ('t', 'h', 'x', 's'):
            d[key] = np.array(d[key])
        print(f"кандидат x={c['x']:4d} r={c['r']:2d}: кадров {len(d['t'])}, "
              f"h {np.min(d['h']):.0f}..{np.max(d['h']):.0f} px, "
              f"размах {np.percentile(d['h'], 95) - np.percentile(d['h'], 5):.0f} px")

    n = len(cand)
    cols = 2
    rows = int(np.ceil(n / cols))
    fig, axes = plt.subplots(rows, cols, figsize=(11, 2.6 * rows), squeeze=False)
    for j, c in enumerate(cand):
        d = tr[j]
        ax = axes[j // cols][j % cols]
        ax.plot(d['t'], d['h'], lw=0.8, color='#1f6fd1')
        ax.axhline(0, color='#999', lw=0.6, ls='--')
        title = f"кандидат {j + 1}: x={c['x']}, r={c['r']}"
        if c.get('current'):
            title += '  (текущий выбор)'
        if c.get('quality') is not None:
            title += f"\nq={c['quality']:.0f} cov={c['coverage']:.2f}"
        ax.set_title(title, fontsize=8)
        ax.set_ylim(-260, 30)
        ax.set_ylabel('высота над кромкой, px', fontsize=7)
        ax.tick_params(labelsize=7)
        ax.grid(True, alpha=0.25)
        if j // cols == rows - 1:
            ax.set_xlabel('время видео, с', fontsize=7)
    for j in range(n, rows * cols):
        axes[j // cols][j % cols].axis('off')
    fig.suptitle(f'{calib["video"]}: кандидаты коридора шарика '
                 f'(прыгающая траектория = шарик)', fontsize=10)
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    svg = os.path.join(FIG, f'candidates_{args.tag}.svg')
    png = os.path.join(PIC, f'candidates_{args.tag}.png')
    fig.savefig(svg)
    fig.savefig(png, dpi=150)
    plt.close(fig)
    print('записано', svg, 'и', png)

    # контактный лист: кадр в середине интервала
    mid_t = 0.5 * (t0 + t1)
    mid_frame = min(edges, key=lambda e: abs(e[1] - mid_t))
    base = video.read(mid_frame[0])
    if base is not None:
        base = cv2.cvtColor(base, cv2.COLOR_GRAY2BGR)
        tile_w, tile_h = 360, 640
        sheet = np.full((tile_h * rows, tile_w * cols, 3), 30, np.uint8)
        for j, c in enumerate(cand):
            d = tr[j]
            im = base.copy()
            k = int(np.argmin(np.abs(d['t'] - mid_t))) if len(d['t']) else 0
            if len(d['t']):
                cx = int(round(d['x'][k]))
                cy = int(round(mid_frame[2] - d['h'][k]))
                cv2.circle(im, (cx, cy), c['r'], (0, 255, 0), 2)
                cv2.drawMarker(im, (cx, cy), (0, 0, 255), cv2.MARKER_CROSS, 14, 2)
            label = f"cand {j + 1}: x={c['x']} r={c['r']}"
            if c.get('current'):
                label += ' (selected)'
            cv2.putText(im, label, (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                        (0, 0, 0), 3, cv2.LINE_AA)
            cv2.putText(im, label, (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                        (255, 255, 255), 1, cv2.LINE_AA)
            im = cv2.resize(im, (tile_w, tile_h))
            r0 = (j // cols) * tile_h
            c0 = (j % cols) * tile_w
            sheet[r0:r0 + tile_h, c0:c0 + tile_w] = im
        out = os.path.join(PIC, f'candidates_{args.tag}_frames.png')
        cv2.imwrite(out, sheet)
        print('записано', out)


if __name__ == '__main__':
    main()
