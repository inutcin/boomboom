"""Автокалибровка сцены по первым секундам видео.

Определяет без ручных координат:
  * кромку стола и период её колебаний;
  * дрейф камеры (съёмка с рук);
  * коридор шарика (ось трубки) и видимый радиус чёрного шарика.

Приоры установки:
  * кромка стола — длинная горизонтальная ступень яркости, которая
    периодически колеблется по вертикали.  Ищем строку с максимальным
    произведением «сила градиента * горизонтальная когерентность²»;
  * шарик — единственный гладкий тёмный диск, который периодически
    (в такт столу) смещается ОТНОСИТЕЛЬНО кромки стола;
  * статичные тёмные детали и детали, жёстко связанные со столом, дают
    нулевую периодическую составляющую в системе координат стола.

Выход: calib.json
"""
import argparse
import json
import os
import sys

import numpy as np
import cv2

from common import Video, dark_disc_score, edge_subpix, phase_drift, row_edge_score

HERE = os.path.dirname(os.path.abspath(__file__))
BALL_DIAMETER_MM = 10.0
PHASE_BINS = 12
EDGE_GATE = 65.0


def edge_scan(video, t0, t1, step, polarity=+1, gate=EDGE_GATE):
    rows = []
    h = video.height
    lo, hi = int(0.25 * h), int(0.93 * h)
    for i, t, g in video.frames(t0, t1, step):
        score, d, coh = row_edge_score(g, polarity)
        k = lo + int(np.argmax(score[lo:hi]))
        off = edge_subpix(d, k) - k
        rows.append(dict(frame=i, t=t, y=k + off, strength=float(d[k]),
                         coh=float(coh[k]), score=float(score[k])))
    return rows


def edge_period(ys, fps, step):
    """Период колебаний кромки: автокорреляция (устойчивее FFT)."""
    v = np.array(ys, float)
    good = np.isfinite(v)
    if good.sum() < 16:
        return None, None, 0.0
    v = v[good]
    n = len(v)
    dt = step / fps
    x = np.arange(n, dtype=float)
    trend = np.polyval(np.polyfit(x, v, 1), x)
    v = v - trend
    ac = np.correlate(v, v, 'full')[n - 1:]
    if ac[0] <= 0:
        return None, None, 0.0
    ac /= ac[0]
    lo = max(2, int(np.ceil(0.5 / dt)))
    hi = min(n - 2, int(np.floor(3.0 / dt)))
    if hi <= lo:
        return None, None, 0.0
    k = lo + int(np.argmax(ac[lo:hi]))
    # параболическое уточнение лага
    lag = float(k)
    if 0 < k < n - 1:
        den = ac[k - 1] - 2 * ac[k] + ac[k + 1]
        if abs(den) > 1e-9:
            lag += float(np.clip(0.5 * (ac[k - 1] - ac[k + 1]) / den, -0.5, 0.5))
    period = float(lag * dt)
    if period <= 0.1:
        return None, None, 0.0
    return period, 1.0 / period, float(ac[k])


def robust_edge_rows(rows, gate=EDGE_GATE):
    ys = np.array([r['y'] for r in rows], float)
    med = np.median(ys)
    for _ in range(3):
        good = np.abs(ys - med) < gate
        if good.sum() < max(10, 0.3 * len(ys)):
            break
        med = np.median(ys[good])
    for k, r in enumerate(rows):
        r['y'] = r['y'] if abs(r['y'] - med) < gate else np.nan
    return med


def corridor_search(video, t0, t1, step, edges, period, r_list, topk=20):
    """Коридор шарика: кластер тёмных дисков, подвижных относительно стола.

    Для каждого кадра берём top-K кандидатов «тёмный диск» по всем
    радиусам, затем группируем их по x.  Шарик — кластер с высокой
    подвижностью y относительно кромки стола (прыжки) и контактами.
    """
    h, w = video.height, video.width
    e_lookup = {r['frame']: r['y'] for r in edges if np.isfinite(r['y'])}
    e_all = list(e_lookup.values())
    if not e_all:
        return []
    e_min, e_max = min(e_all), max(e_all)
    y0 = max(0, int(e_min - 280))
    y1 = min(h, int(e_max + 16))
    x0 = int(0.12 * w)
    x1 = int(0.88 * w)
    frames = [(i, t, g) for i, t, g in video.frames(t0, t1, step)]
    if len(frames) > 110:
        keep = np.linspace(0, len(frames) - 1, 110).astype(int)
        frames = [frames[k] for k in keep]
    tt = np.array([t for (_, t, _) in frames])
    phases = np.mod(tt / period, 1.0) if period else None
    cands = []          # (frame_idx, score, x, yrel, r)
    for fi, (i, t, g) in enumerate(frames):
        e = e_lookup.get(i, np.nan)
        if not np.isfinite(e):
            continue
        band = g[y0:y1, x0:x1]
        raw = []
        for r in r_list:
            R = int(np.ceil(1.7 * r))
            if band.shape[0] < 2 * R + 2 or band.shape[1] < 2 * R + 2:
                continue
            sc = dark_disc_score(band, r)
            tmp = sc.copy()
            for _ in range(3):
                _, mx, _, ml = cv2.minMaxLoc(tmp)
                if mx <= 1.0:
                    break
                raw.append((float(mx), ml[0] + x0 + R, ml[1] + y0 + R, r))
                yl = max(0, ml[1] - r)
                yh = min(tmp.shape[0], ml[1] + r + 1)
                xl = max(0, ml[0] - r)
                xh = min(tmp.shape[1], ml[0] + r + 1)
                tmp[yl:yh, xl:xh] = -1e9
        raw.sort(reverse=True)
        kept = []
        for sc, cx, cy, rr in raw:
            if all(abs(cx - o[1]) > max(rr, o[3]) or abs(cy - o[2]) > max(rr, o[3]) for o in kept):
                kept.append((sc, cx, cy, rr))
            if len(kept) >= topk:
                break
        for sc, cx, cy, rr in kept:
            rel = cy - e
            if -320.0 < rel < 10.0:
                cands.append((fi, sc, float(cx), float(rel), int(rr), float(cy), float(e)))
    if not cands:
        return []
    T = len(frames)
    cands_arr = np.array([(c[1], c[2], c[3], c[4]) for c in cands])
    frames_arr = np.array([c[0] for c in cands])
    xs = cands_arr[:, 1]
    rel = cands_arr[:, 2]
    rs = cands_arr[:, 3]
    scs = cands_arr[:, 0]
    binw = 4
    bins = np.arange(x0, x1 + binw, binw)
    results = []
    for xc in bins:
        # приор установки: трубка с шариком находится около центра станка
        if abs((xc + binw / 2) - 0.5 * w) > 0.18 * w:
            continue
        sel = np.abs(xs - (xc + binw / 2)) <= 6.0
        if sel.sum() < 8:
            continue
        cov = len(set(frames_arr[sel].tolist())) / T
        if cov < 0.12:
            continue
        yv = rel[sel]
        spread = float(np.percentile(yv, 90) - np.percentile(yv, 10))
        contact = float((yv > -60.0).mean())
        q = float(np.median(scs[sel]))
        phases_amp = 0.0
        if phases is not None:
            ph = phases[frames_arr[sel]]
            b = np.floor(ph * PHASE_BINS).astype(int)
            means = [yv[b == bb].mean() for bb in range(PHASE_BINS) if (b == bb).sum() >= 2]
            phases_amp = float(np.std(means)) if len(means) >= 4 else 0.0
        # мягкий приор установки: трубка с шариком — около центра станка
        center_w = float(np.exp(-0.5 * ((xc + binw / 2 - 0.5 * w) / (0.13 * w)) ** 2))
        if spread < 12.0 or contact < 0.02 or spread > 220.0:
            score = 0.0
        else:
            score = q ** 1.5 * spread * cov * (0.5 + 0.5 * center_w)
        results.append(dict(x=float(xc + binw / 2), quality=q, amp=spread,
                            phase_amp=phases_amp, contact=contact, coverage=cov,
                            center=center_w, score=float(score),
                            r=int(np.median(rs[sel]))))
    if not results:
        return []
    results.sort(key=lambda d: d['score'], reverse=True)
    # уточняем x/r по кандидатам лучшего кластера
    best = dict(results[0])
    sel = np.abs(xs - best['x']) <= 8.0
    best['x'] = int(round(float(np.median(xs[sel]))))
    near = sel & (np.abs(rs - best['r']) <= 4)
    if near.sum() >= 4:
        best['r'] = int(round(float(np.median(rs[near]))))
    best['candidates'] = results[:10]
    return [best]


def pick_best(results):
    results = [r for r in results if r['score'] > 2.0 and r['amp'] > 4.0]
    if not results:
        return None
    results.sort(key=lambda d: d['score'], reverse=True)
    best = dict(results[0])
    if 'candidates' not in best:
        best['candidates'] = results[:8]
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('video')
    ap.add_argument('--t0', type=float, default=0.0)
    ap.add_argument('--t1', type=float, default=15.0)
    ap.add_argument('--step', type=int, default=3)
    ap.add_argument('--out', default=os.path.join(HERE, 'calib.json'))
    ap.add_argument('--radius-min', type=int, default=6)
    ap.add_argument('--radius-max', type=int, default=28)
    args = ap.parse_args()

    video = Video(args.video)
    print(f'видео {os.path.basename(args.video)}: {video.width}x{video.height}, '
          f'{video.fps:.2f} fps, {video.n} кадров ({video.duration:.1f} с)')

    # полярность кромки
    rows_pos = edge_scan(video, args.t0, min(args.t1, args.t0 + 3.0), max(2, args.step))
    rows_neg = edge_scan(video, args.t0, min(args.t1, args.t0 + 3.0), max(2, args.step), -1)
    sp = np.median([r['score'] for r in rows_pos])
    sn = np.median([r['score'] for r in rows_neg])
    polarity = +1 if sp >= sn else -1
    print(f'полярность кромки: {"тёмное->светлое" if polarity > 0 else "светлое->тёмное"} '
          f'(score {sp:.1f} vs {sn:.1f})')
    rows = edge_scan(video, args.t0, args.t1, max(2, args.step), polarity)
    med_y = robust_edge_rows(rows)
    ys = [r['y'] for r in rows]
    print(f'кромка стола: медиана y={med_y:.1f} px, '
          f'размах {np.nanmin(ys):.1f}..{np.nanmax(ys):.1f} px')
    period, f0, prom = edge_period(ys, video.fps, max(2, args.step))
    if period is None:
        print('ОШИБКА: период стола не найден', file=sys.stderr)
        sys.exit(2)
    print(f'период стола: {period:.3f} с ({f0:.3f} Гц), '
          f'когерентность {np.nanmedian([r["coh"] for r in rows]):.2f}')

    drift = []
    ref = video.read(0)
    h, w = video.height, video.width
    win = (int(0.10 * w), int(0.02 * h), int(0.90 * w), int(0.28 * h))
    for i, t, g in video.frames(args.t0, args.t1, max(2, args.step)):
        dx, dy, resp = phase_drift(ref, g, win)
        drift.append((t, dx, dy, resp))
    dx = np.array([d[1] for d in drift])
    dy = np.array([d[2] for d in drift])
    print(f'дрейф камеры: dx {dx.min():.1f}..{dx.max():.1f} px, '
          f'dy {dy.min():.1f}..{dy.max():.1f} px')

    radii = list(range(args.radius_min, args.radius_max + 1, 2))
    print('поиск коридора шарика по радиусам', radii, '...')
    results = corridor_search(video, args.t0, args.t1, max(2, args.step),
                              rows, period, radii)
    best = pick_best(results)
    if best is None:
        print('ОШИБКА: коридор шарика не найден', file=sys.stderr)
        print(json.dumps(results, indent=1)[:4000], file=sys.stderr)
        sys.exit(2)
    s_px_per_mm = 2.0 * best['r'] / BALL_DIAMETER_MM
    print(f"коридор шарика: x={best['x']} px, видимый радиус r={best['r']} px "
          f"({s_px_per_mm:.2f} px/мм), качество {best['quality']:.1f}, "
          f"амплитуда относительно стола {best['amp']:.1f} px, "
          f"у стола {best['contact']:.2f}")
    for c in best['candidates']:
        print(f"  кандидат r={c['r']:2d} x={c['x']:4.0f} quality={c['quality']:6.1f} "
              f"amp={c['amp']:5.1f} near={c['contact']:.2f} cov={c['coverage']:.2f} "
              f"score={c['score']:9.1f}")

    calib = dict(video=os.path.basename(args.video),
                 video_path=os.path.abspath(args.video),
                 t0=args.t0, t1=args.t1, step=max(2, args.step),
                 width=video.width, height=video.height, fps=video.fps,
                 n_frames=video.n,
                 table_polarity=int(polarity),
                 table_edge_y=float(med_y),
                 table_edge_y_min=float(np.nanmin(ys)),
                 table_edge_y_max=float(np.nanmax(ys)),
                 table_period_s=float(period),
                 table_freq_hz=float(f0),
                 table_coherence=float(np.nanmedian([r['coh'] for r in rows])),
                 camera_dx_min=float(dx.min()), camera_dx_max=float(dx.max()),
                 camera_dy_min=float(dy.min()), camera_dy_max=float(dy.max()),
                 ball_x=int(best['x']), ball_r_px=int(best['r']),
                 ball_diameter_mm=BALL_DIAMETER_MM,
                 s_px_per_mm=float(s_px_per_mm),
                 corridor_quality=float(best['quality']),
                 corridor_amp_px=float(best['amp']),
                 corridor_phase_amp_px=float(best['phase_amp']),
                 corridor_contact_frac=float(best['contact']),
                 corridor_candidates=best['candidates'])
    with open(args.out, 'w') as f:
        json.dump(calib, f, indent=1, ensure_ascii=False)
    print('записано', args.out)


if __name__ == '__main__':
    main()
