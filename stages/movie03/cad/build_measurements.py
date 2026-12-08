"""Измерения по результатам трекинга.

Вход:  calib.json, table.csv, ball.csv
Выход: measurements.csv, impacts.csv, summary.json

Ключевые шаги:
  * дно выемки Y_rec = a*Y_edge + b восстанавливается по нижней
    огибающей траектории шарика (контакты);
  * зазор = (Y_rec - низ шарика) / s;
  * удар — локальный максимум низа шарика у стола; субкадровое время —
    корень параболы зазора по кадрам до/после контакта;
  * скорости/ускорения: SG для стола, квадратичные подгонки на участках
    свободного полёта для шарика;
  * коэффициент замедления k = sqrt(g / |a_video|) по свободному полёту.
"""
import argparse
import sys
import csv
import json
import math
import os

import numpy as np

from common import hampel, sg_series, write_csv

HERE = os.path.dirname(os.path.abspath(__file__))
G = 9810.0  # мм/с^2
K_SLOWMO = 16.0  # официальное замедление видео (задано пользователем)


def load_csv(path):
    with open(path) as f:
        return list(csv.DictReader(f))


def fnum(v):
    return float(v) if v not in ('', None) else np.nan


def quantify(y, valid, k=2):
    y = np.array(y, float)
    med = hampel(np.where(valid, y, np.nan), k)
    out = np.where(valid, y, np.nan)
    bad = valid & np.isfinite(med) & (np.abs(out - med) > 25.0)
    out[bad] = np.nan
    return out


def lower_envelope_fit(yt, yb_bottom, valid, s_px_per_mm, nbins=14):
    """Y_rec = a*Y_edge + b по нижней огибающей траектории шарика."""
    yt = np.asarray(yt, float)
    ybb = np.asarray(yb_bottom, float)
    ok = np.isfinite(yt) & np.isfinite(ybb) & valid
    if ok.sum() < 8:
        return 1.0, float(np.nanmedian(ybb - yt)), float('nan'), 0
    lo, hi = np.nanpercentile(yt[ok], [1, 99])
    bins = np.linspace(lo, hi + 1e-6, nbins + 1)
    xs, ys = [], []
    for i in range(nbins):
        m = ok & (yt >= bins[i]) & (yt < bins[i + 1])
        if m.sum() >= 3:
            xs.append(float(np.median(yt[m])))
            ys.append(float(np.percentile(ybb[m], 90)))
    if len(xs) < 3:
        return 1.0, float(np.nanmedian(ybb[ok] - yt[ok])), float('nan'), 0
    xs = np.array(xs)
    ys = np.array(ys)
    a, b = 1.0, float(np.median(ys - xs))
    keep = np.ones(len(xs), bool)
    for _ in range(8):
        if keep.sum() < 3:
            break
        A = np.vstack([xs[keep], np.ones(keep.sum())]).T
        (a, b), _, _, _ = np.linalg.lstsq(A, ys[keep], rcond=None)
        res = ys - (a * xs + b)
        mad = np.median(np.abs(res[keep] - np.median(res[keep])))
        keep = np.abs(res) < max(2.5 * s_px_per_mm, 3.0 * mad, 4.0)
        if keep.sum() < 3:
            break
    rms = float(np.sqrt(np.mean((ys[keep] - (a * xs[keep] + b)) ** 2))) if keep.any() else float('nan')
    return float(a), float(b), rms, int(keep.sum())


def local_maxima(y, valid, dist=8, prom=2.0):
    peaks = []
    for i in range(2, len(y) - 2):
        if not valid[i] or not np.isfinite(y[i]):
            continue
        if y[i] >= y[i - 1] and y[i] >= y[i + 1]:
            a = max(0, i - 10)
            b = min(len(y), i + 11)
            seg = y[a:b][valid[a:b] & np.isfinite(y[a:b])]
            if len(seg) < 3 or (y[i] - np.min(seg)) < prom:
                continue
            if not peaks or i - peaks[-1] > dist:
                peaks.append(i)
            elif y[i] > y[peaks[-1]]:
                peaks[-1] = i
    return peaks


def quadratic_fit(t, y):
    A = np.vstack([t ** 2, t, np.ones(len(t))]).T
    coef, _, _, _ = np.linalg.lstsq(A, y, rcond=None)
    pred = A @ coef
    rms = float(np.sqrt(np.mean((y - pred) ** 2)))
    return coef, rms


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('calib', nargs='?', default=os.path.join(HERE, 'calib.json'))
    ap.add_argument('--table', default=os.path.join(HERE, 'table.csv'))
    ap.add_argument('--ball', default=os.path.join(HERE, 'ball.csv'))
    ap.add_argument('--out', default=os.path.join(HERE, 'measurements.csv'))
    ap.add_argument('--tag', default='')
    args = ap.parse_args()

    calib = json.load(open(args.calib))
    s = float(calib['s_px_per_mm'])
    r_px = float(calib['ball_r_px'])
    table = load_csv(args.table)
    ball = load_csv(args.ball)
    n = min(len(table), len(ball))
    t = np.array([fnum(table[i]['t']) for i in range(n)])
    yt = np.array([fnum(table[i]['y']) for i in range(n)])
    yb = np.array([fnum(ball[i]['y_center']) for i in range(n)])
    src = [ball[i]['source'] for i in range(n)]
    r_frame = np.array([fnum(ball[i]['r']) if ball[i]['r'] else r_px for i in range(n)])
    valid_t = np.isfinite(yt)
    if valid_t.sum() > 4:
        yt = hampel(yt, 2)
    valid_b = np.isfinite(yb)
    yb = quantify(yb, valid_b, 2)
    valid_b = np.isfinite(yb)
    yb = np.where(valid_b, yb, np.nan)
    vis_only = valid_b & np.array([s_ == 'visible' for s_ in src])

    # высота центра шарика над кромкой: u = yt - yb.
    # Контакт — локальный минимум u (шарик ближе всего к столу); это же
    # минимум зазора, поэтому удар визуально совпадает с минимумом gap(t).
    uu = yt - yb
    u_valid = uu[valid_b & np.isfinite(uu)]
    if len(u_valid) < 10:
        print('ОШИБКА: слишком мало видимых кадров шарика', file=sys.stderr)
        sys.exit(2)
    peaks = local_maxima(-uu, valid_b & np.isfinite(uu), dist=8, prom=2.0)
    if len(peaks) >= 3:
        u0 = float(np.median(uu[peaks]))
    else:
        u0 = float(np.percentile(u_valid, 5))
    yrec = yt + (r_px - u0)          # при u=u0 низ шарика = yrec
    ybb = yb + r_frame
    gap_mm = (uu - u0) / s
    gap_mm = np.where(np.isfinite(gap_mm), np.maximum(gap_mm, 0.0), np.nan)
    print(f'контакт: u0={u0:.2f} px (медиана {len(peaks)} минимумов), '
          f'дно выемки = кромка + {r_px - u0:.2f} px')

    # ноль координаты — среднее дно выемки
    y0 = float(np.nanmean(yrec[np.isfinite(yrec)]))
    z_table = -(yrec - y0) / s
    z_ball_c = -(yb - y0) / s
    z_ball_b = -(ybb - y0) / s

    # производные стола
    zt_s, vt, at = sg_series(z_table, np.isfinite(z_table), window=17, order=3)

    # ---------- удары ----------
    # Удар = локальный МИНИМУМ высоты центра над кромкой u = yt - yb,
    # то есть минимум зазора gap(t).  Время — вершина параболы u(t).
    sc = np.array([fnum(ball[i]['score']) if ball[i]['score'] else 0.0 for i in range(n)])
    impacts = []
    used = []
    for i in peaks:
        if used and i - used[-1] < 8:
            continue
        if not np.isfinite(gap_mm[i]) or gap_mm[i] > 3.0:
            continue
        # полёт ДО и ПОСЛЕ: шарик должен отрываться от стола с обеих сторон
        before = gap_mm[max(0, i - 15):i]
        after = gap_mm[i + 1:min(n, i + 16)]
        fb = float(np.nanmax(before)) if np.isfinite(before).any() else np.nan
        fa = float(np.nanmax(after)) if np.isfinite(after).any() else np.nan
        if not (np.isfinite(fb) and np.isfinite(fa) and fb >= 2.0 and fa >= 2.0):
            continue
        # субкадровое время — вершина параболы u(t) (минимум = касание)
        lo = max(1, i - 3)
        hi = min(n, i + 4)
        idx = np.array([k for k in range(lo, hi) if np.isfinite(uu[k])])
        ts = float(t[i])
        if len(idx) >= 4:
            coef, _ = quadratic_fit(t[idx], uu[idx])
            if coef[0] > 1e-9:
                tv = -coef[1] / (2 * coef[0])
                if t[i] - 0.12 <= tv <= t[i] + 0.12:
                    ts = float(tv)
        k0 = i
        zt = float(np.interp(ts, t, z_table))
        # скорости до/после по локальным параболам
        def fit_vel(a, b, tstar, before_flag):
            idx = np.array([k for k in range(a, b) if vis_only[k] and np.isfinite(gap_mm[k]) and gap_mm[k] > 0.8
                            and ((t[k] < tstar) if before_flag else (t[k] > tstar))])
            if len(idx) < 3:
                idx = np.array([k for k in range(a, b) if vis_only[k]
                                and ((t[k] < tstar) if before_flag else (t[k] > tstar))])
            if len(idx) < 3:
                return np.nan
            coef, rmsf = quadratic_fit(t[idx], z_ball_b[idx])
            vv = 2 * coef[0] * tstar + coef[1]
            if rmsf > 2.0 or abs(vv) > 150:
                return np.nan
            return float(vv)
        vb_pre = fit_vel(max(0, k0 - 11), max(1, k0 - 1), ts, True)
        vb_post = fit_vel(min(n - 1, k0 + 1), min(n, k0 + 11), ts, False)
        vtt = float(np.interp(ts, t, vt))
        # если скорость подлёта измерима, она должна быть направлена к столу
        if np.isfinite(vb_pre) and (vtt - vb_pre) <= 2.0:
            continue
        e = np.nan
        if np.isfinite(vb_pre) and np.isfinite(vb_post) and (vtt - vb_pre) > 2.0:
            ee = (vb_post - vtt) / (vtt - vb_pre)
            if -0.05 <= ee <= 1.3:
                e = ee
        gap_min = float(np.nanmin(gap_mm[max(0, k0 - 3):min(n, k0 + 4)]))
        impacts.append(dict(id=len(impacts) + 1, frame=float(ts * calib['fps']), t_video=float(ts),
                            z_table=zt, z_ball_center=zt + r_px / s, z_ball_bottom=zt,
                            v_table=vtt, v_ball_pre=vb_pre, v_ball_post=vb_post,
                            e=e, note='gap_min', gap_peak=float(gap_mm[i]),
                            gap_min=gap_min, flight_before=fb, flight_after=fa,
                            score=float(sc[i]) if np.isfinite(sc[i]) else np.nan))
        used.append(i)
    impacts.sort(key=lambda d: d['t_video'])
    merged = []
    for im in impacts:
        if merged and im['t_video'] - merged[-1]['t_video'] < 0.25:
            a = merged[-1]
            sa = abs(a['v_ball_pre']) if np.isfinite(a['v_ball_pre']) else -1
            sb = abs(im['v_ball_pre']) if np.isfinite(im['v_ball_pre']) else -1
            if sb > sa:
                merged[-1] = im
        else:
            merged.append(im)
    impacts = merged
    for k, im in enumerate(impacts):
        im['id'] = k + 1
    print('ударов (минимум зазора + полёт >=2 мм до/после):', len(impacts))

    # ---------- производные шарика ----------
    br = sorted(set(int(round(im['frame'])) for im in impacts))
    bounds = [0] + [b for b in br if 0 < b < n] + [n]
    vb = np.full(n, np.nan)
    ab = np.full(n, np.nan)
    fits = []
    for a, b in zip(bounds[:-1], bounds[1:]):
        idx = np.array([k for k in range(a, b) if vis_only[k] and np.isfinite(z_ball_b[k])])
        if len(idx) < 5:
            continue
        coef, rms = quadratic_fit(t[idx], z_ball_b[idx])
        acc = float(2 * coef[0])
        if rms > 2.5 or acc >= 0:
            continue
        vb[idx] = 2 * coef[0] * t[idx] + coef[1]
        ab[idx] = acc
        fits.append(dict(frame0=a + 1, frame1=b, t0=t[a] if a < n else np.nan,
                         t1=t[b - 1] if b > 0 else np.nan, n=len(idx),
                         acc=acc, rms=rms))
    for im in impacts:
        k = int(round(im['frame']))
        ab[max(0, k - 1):min(n, k + 2)] = np.nan

    # ---------- замедление ----------
    flight = vis_only & np.isfinite(gap_mm) & (gap_mm > 2.5)
    near = np.zeros(n, bool)
    for im in impacts:
        k = int(round(im['frame']))
        near[max(0, k - 2):min(n, k + 3)] = True
    flight &= ~near
    segs = []
    i = 0
    while i < n:
        if not flight[i]:
            i += 1
            continue
        j = i
        while j < n and flight[j]:
            j += 1
        if j - i >= 15:
            segs.append((i, j))
        i = j
    accs = []
    for a, b in segs:
        idx = np.arange(a, b)
        coef, rms = quadratic_fit(t[idx], z_ball_b[idx])
        if 2 * coef[0] < 0 and rms < 1.5:
            accs.append((float(2 * coef[0]), b - a, rms, float(t[a]), float(t[b - 1])))
    if accs:
        a_med = float(np.nanmedian([x[0] for x in accs]))
        a_mad = float(np.nanmedian([abs(x[0] - a_med) for x in accs]))
        k_traj = float(np.sqrt(G / abs(a_med))) if a_med < 0 else float('nan')
    else:
        a_med = a_mad = k_traj = float('nan')
    # официальное замедление задано пользователем: k = 16. Оценка k_traj
    # по свободному полёту остаётся только диагностикой адекватности траектории.
    k_time = K_SLOWMO
    print(f'свободный полёт: участков {len(accs)}, a_video={a_med:.3f} мм/с², '
          f'MAD {a_mad:.3f}, k_traj={k_traj:.2f}; принято k={k_time:.1f}')
    for im in impacts:
        im['t_real'] = im['t_video'] / k_time
        im['k_time'] = k_time

    # ---------- фаза ----------
    zc = z_table - np.nanmean(z_table)
    crossings = []
    for i in range(1, n):
        if zc[i - 1] < 0 <= zc[i]:
            crossings.append(i - 1 + (-zc[i - 1]) / (zc[i] - zc[i - 1]))
    phase_cycles = np.zeros(n)
    if len(crossings) >= 2:
        for i in range(n):
            if i <= crossings[0]:
                phase_cycles[i] = 0.0
            elif i >= crossings[-1]:
                phase_cycles[i] = len(crossings) - 1
            else:
                k = int(np.searchsorted(crossings, i) - 1)
                t0, t1 = crossings[k], crossings[k + 1]
                phase_cycles[i] = k + (i - t0) / (t1 - t0)
    phase_deg = np.degrees(phase_cycles * 2 * np.pi) % 360.0

    # ---------- записи ----------
    impact_ids = {}
    for im in impacts:
        k = int(np.clip(round(im['frame']), 0, n - 1))
        impact_ids.setdefault(k, []).append(im['id'])
    rows = []
    for i in range(n):
        rows.append(dict(row_type='frame', frame=int(table[i]['frame']),
                         t_video=round(float(t[i]), 5),
                         t_real=round(float(t[i]) / k_time, 6),
                         table_edge_y=round(float(yt[i]), 3) if np.isfinite(yt[i]) else '',
                         recess_y=round(float(yrec[i]), 3) if np.isfinite(yrec[i]) else '',
                         ball_center_y=round(float(yb[i]), 3) if np.isfinite(yb[i]) else '',
                         ball_bottom_y=round(float(ybb[i]), 3) if np.isfinite(ybb[i]) else '',
                         z_table_mm=round(float(z_table[i]), 3) if np.isfinite(z_table[i]) else '',
                         z_ball_center_mm=round(float(z_ball_c[i]), 3) if np.isfinite(z_ball_c[i]) else '',
                         z_ball_bottom_mm=round(float(z_ball_b[i]), 3) if np.isfinite(z_ball_b[i]) else '',
                         gap_mm=round(float(gap_mm[i]), 3) if np.isfinite(gap_mm[i]) else '',
                         v_table_mm_s=round(float(vt[i]), 2) if np.isfinite(vt[i]) else '',
                         a_table_mm_s2=round(float(at[i]), 2) if np.isfinite(at[i]) else '',
                         v_ball_mm_s=round(float(vb[i]), 2) if np.isfinite(vb[i]) else '',
                         a_ball_mm_s2=round(float(ab[i]), 2) if np.isfinite(ab[i]) else '',
                         v_table_real_mm_s=round(float(vt[i]) * k_time, 2) if np.isfinite(vt[i]) else '',
                         a_table_real_mm_s2=round(float(at[i]) * k_time ** 2, 2) if np.isfinite(at[i]) else '',
                         v_ball_real_mm_s=round(float(vb[i]) * k_time, 2) if np.isfinite(vb[i]) else '',
                         a_ball_real_mm_s2=round(float(ab[i]) * k_time ** 2, 2) if np.isfinite(ab[i]) else '',
                         phase_deg=round(float(phase_deg[i]), 3),
                         valid_ball=int(bool(valid_b[i])),
                         source=src[i],
                         impact_id=';'.join(map(str, impact_ids.get(i, [])))))
        if i in impact_ids:
            for iid in impact_ids[i]:
                im = next(x for x in impacts if x['id'] == iid)
                rows.append(dict(row_type='impact', frame=round(im['frame'], 3),
                                 t_video=round(im['t_video'], 5),
                                 t_real=round(im['t_real'], 6),
                                 table_edge_y=round(float(np.interp(im['t_video'], t, yt)), 3),
                                 recess_y=round(float(np.interp(im['t_video'], t, yrec)), 3),
                                 ball_center_y=round(float(np.interp(im['t_video'], t, yrec) - r_px), 3),
                                 ball_bottom_y=round(float(np.interp(im['t_video'], t, yrec)), 3),
                                 z_table_mm=round(im['z_table'], 3),
                                 z_ball_center_mm=round(im['z_ball_center'], 3),
                                 z_ball_bottom_mm=round(im['z_ball_bottom'], 3),
                                 gap_mm=0.0,
                                 v_table_mm_s=round(im['v_table'], 2),
                                 a_table_mm_s2='',
                                 v_ball_mm_s='', a_ball_mm_s2='',
                                 v_table_real_mm_s=round(im['v_table'] * k_time, 2),
                                 a_table_real_mm_s2='',
                                 v_ball_real_mm_s='', a_ball_real_mm_s2='',
                                 phase_deg=round(float(np.interp(im['t_video'], t, phase_deg)), 3),
                                 valid_ball=1, source='impact',
                                 impact_id=str(iid)))
    rows.sort(key=lambda r: float(r['t_video']))
    write_csv(args.out, rows)

    imp_rows = []
    for im in impacts:
        imp_rows.append(dict(id=im['id'], frame=round(im['frame'], 3),
                             t_video=round(im['t_video'], 5),
                             t_real=round(im['t_real'], 6),
                             z_table=round(im['z_table'], 3),
                             z_ball_center=round(im['z_ball_center'], 3),
                             gap_peak=round(im['gap_peak'], 3),
                             gap_min=round(im['gap_min'], 3),
                             flight_before_mm=round(im['flight_before'], 3),
                             flight_after_mm=round(im['flight_after'], 3),
                             v_table=round(im['v_table'], 2) if np.isfinite(im['v_table']) else '',
                             v_ball_pre=round(im['v_ball_pre'], 2) if np.isfinite(im['v_ball_pre']) else '',
                             v_ball_post=round(im['v_ball_post'], 2) if np.isfinite(im['v_ball_post']) else '',
                             v_table_real=round(im['v_table'] * k_time, 2) if np.isfinite(im['v_table']) else '',
                             v_ball_pre_real=round(im['v_ball_pre'] * k_time, 2) if np.isfinite(im['v_ball_pre']) else '',
                             v_ball_post_real=round(im['v_ball_post'] * k_time, 2) if np.isfinite(im['v_ball_post']) else '',
                             e=round(im['e'], 4) if np.isfinite(im['e']) else '',
                             criterion=im['note'],
                             score=round(im['score'], 2) if np.isfinite(im['score']) else ''))
    sfx = f'_{args.tag}' if args.tag else ''
    write_csv(os.path.join(HERE, f'impacts{sfx}.csv'), imp_rows)
    e_rows = []
    for im in impacts:
        e_rows.append(dict(id=im['id'], t_video=round(im['t_video'], 5),
                           t_real=round(im['t_real'], 6),
                           e=round(im['e'], 4) if np.isfinite(im['e']) else '',
                           v_ball_pre=round(im['v_ball_pre'], 2) if np.isfinite(im['v_ball_pre']) else '',
                           v_ball_post=round(im['v_ball_post'], 2) if np.isfinite(im['v_ball_post']) else '',
                           v_table=round(im['v_table'], 2) if np.isfinite(im['v_table']) else '',
                           gap_min=round(im['gap_min'], 3)))
    write_csv(os.path.join(HERE, f'e_vs_impact{sfx}.csv'), e_rows)

    zt_arr = np.array([v for v in z_table if np.isfinite(v)])
    summary = dict(
        video=calib['video'], t0=calib['t0'], t1=calib['t1'],
        n_frames=int(n), fps=calib['fps'],
        s_px_per_mm=s, ball_r_px=r_px,
        table_period_s=calib['table_period_s'],
        table_freq_hz=calib['table_freq_hz'],
        table_stroke_mm=float(np.nanmax(z_table) - np.nanmin(z_table)),
        recess_model='Y_rec = Y_edge + (r - u0); u0 = min height of center above edge',
        contact_u0_px=float(u0), recess_offset_px=float(r_px - u0),
        n_valid_ball=int(valid_b.sum()),
        valid_frac=float(valid_b.mean()),
        n_absent=int(sum(1 for x in src if x == 'absent')),
        n_interp=int(sum(1 for x in src if x == 'interp')),
        first_valid_s=float(t[int(np.argmax(valid_b))]) if valid_b.any() else float('nan'),
        last_valid_s=float(t[len(valid_b) - 1 - int(np.argmax(valid_b[::-1]))]) if valid_b.any() else float('nan'),
        n_impacts=len(impacts),
        impact_rate_hz=len(impacts) / (t[-1] - t[0]) if len(t) > 1 else float('nan'),
        e_median=float(np.nanmedian([im['e'] for im in impacts])) if impacts else float('nan'),
        n_e_valid=int(sum(1 for im in impacts if np.isfinite(im['e']))),
        slow_motion_k=float(k_time),
        k_trajectory=float(k_traj) if np.isfinite(k_traj) else None,
        acc_video_median_mm_s2=a_med,
        acc_video_mad=a_mad,
        acc_real_median_mm_s2=float(a_med * k_time ** 2) if np.isfinite(a_med) else None,
        n_flight_fits=len(accs),
        flight_fits=[dict(acc=round(x[0], 4), n=x[1], rms=round(x[2], 4),
                          t0=round(x[3], 3), t1=round(x[4], 3)) for x in accs],
        ball_fit_rms_median=float(np.nanmedian([f['rms'] for f in fits])) if fits else float('nan'),
    )
    with open(os.path.join(HERE, f'summary{sfx}.json'), 'w') as f:
        json.dump(summary, f, indent=1, ensure_ascii=False)
    print(json.dumps({k: (round(v, 4) if isinstance(v, float) else v)
                      for k, v in summary.items() if k not in ('flight_fits',)},
                     indent=1, ensure_ascii=False))
    print('записано', args.out)


if __name__ == '__main__':
    main()
