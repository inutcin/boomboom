"""Анализ реалистичности трекинга по результатам измерений.

Вход:  calib.json, measurements.csv, impacts.csv, summary.json
Выход: analysis.json (и печать в stdout)
"""
import argparse
import csv
import json
import os

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
G = 9810.0


def load(path):
    with open(path) as f:
        return list(csv.DictReader(f))


def fnum(v):
    return float(v) if v not in ('', None) else np.nan


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('calib')
    ap.add_argument('--measurements', default=os.path.join(HERE, 'measurements.csv'))
    ap.add_argument('--impacts', default=os.path.join(HERE, 'impacts.csv'))
    ap.add_argument('--summary', default=os.path.join(HERE, 'summary.json'))
    ap.add_argument('--out', default=os.path.join(HERE, 'analysis.json'))
    args = ap.parse_args()
    calib = json.load(open(args.calib))
    rows = load(args.measurements)
    frames = [r for r in rows if r['row_type'] == 'frame']
    imp = load(args.impacts) if os.path.exists(args.impacts) else []
    summ = json.load(open(args.summary)) if os.path.exists(args.summary) else {}

    t = np.array([fnum(r['t_video']) for r in frames])
    yt = np.array([fnum(r['table_edge_y']) for r in frames])
    yb = np.array([fnum(r['ball_center_y']) for r in frames])
    ybb = np.array([fnum(r['ball_bottom_y']) for r in frames])
    yrec = np.array([fnum(r['recess_y']) for r in frames])
    gap = np.array([fnum(r['gap_mm']) for r in frames])
    src = [r['source'] for r in frames]
    vb = np.array([fnum(r['v_ball_mm_s']) for r in frames])
    ab = np.array([fnum(r['a_ball_mm_s2']) for r in frames])

    valid = np.isfinite(yb)
    # непрерывность видимого трека
    jumps = []
    for i in range(1, len(yb)):
        if valid[i] and valid[i - 1]:
            jumps.append(abs(yb[i] - yb[i - 1]))
    jumps = np.array(jumps) if jumps else np.array([np.nan])

    k = summ.get('slow_motion_k', np.nan)
    a_med = summ.get('acc_video_median_mm_s2', np.nan)
    flight = summ.get('flight_fits', [])
    a_exp = -G / (k * k) if np.isfinite(k) and k > 0 else np.nan
    if flight:
        accs = np.array([f['acc'] for f in flight])
        rmss = np.array([f['rms'] for f in flight])
        rel_err = np.abs(accs - a_med) / abs(a_med) if np.isfinite(a_med) and a_med != 0 else np.array([np.nan])
    else:
        accs = rmss = rel_err = np.array([np.nan])

    # удары
    ti = np.array([fnum(x['t_video']) for x in imp]) if imp else np.array([])
    ee = np.array([fnum(x['e']) for x in imp]) if imp else np.array([])
    dti = np.diff(ti) if len(ti) > 1 else np.array([np.nan])
    e_valid = ee[np.isfinite(ee)]

    # периодичность стола по треку
    per = np.nan
    if len(t) > 30:
        v = yt - np.nanmean(yt)
        v = np.where(np.isfinite(v), v, 0)
        ac = np.correlate(v, v, 'full')[len(v) - 1:]
        if ac[0] > 0:
            ac = ac / ac[0]
            dt = float(np.median(np.diff(t)))
            lo = max(2, int(0.4 / dt)); hi = min(len(ac) - 2, int(3.0 / dt))
            kk = lo + int(np.argmax(ac[lo:hi]))
            per = kk * dt

    out = dict(
        video=calib['video'], tag=os.path.basename(args.calib).replace('calib_', '').replace('.json', ''),
        n_frames=len(frames), valid_frac=float(valid.mean()),
        valid_frames=int(valid.sum()),
        sources={s: int(src.count(s)) for s in sorted(set(src))},
        table_edge_std_px=float(np.nanstd(yt)),
        table_edge_range_px=float(np.nanmax(yt) - np.nanmin(yt)),
        table_period_track_s=float(per),
        ball_y_range_px=float(np.nanmax(yb) - np.nanmin(yb)) if valid.any() else float('nan'),
        ball_y_range_mm=float((np.nanmax(yb) - np.nanmin(yb)) / calib['s_px_per_mm']) if valid.any() else float('nan'),
        gap_max_mm=float(np.nanmax(gap)) if np.isfinite(gap).any() else float('nan'),
        gap_median_mm=float(np.nanmedian(gap)) if np.isfinite(gap).any() else float('nan'),
        max_jump_px=float(np.nanmax(jumps)), jump_p95_px=float(np.nanpercentile(jumps, 95)),
        n_impacts=len(imp),
        impact_interval_median_s=float(np.nanmedian(dti)) if len(dti) else float('nan'),
        impact_rate_hz=float(1.0 / np.nanmedian(dti)) if len(dti) and np.isfinite(np.nanmedian(dti)) else float('nan'),
        e_median=float(np.nanmedian(e_valid)) if len(e_valid) else float('nan'),
        e_min=float(np.nanmin(e_valid)) if len(e_valid) else float('nan'),
        e_max=float(np.nanmax(e_valid)) if len(e_valid) else float('nan'),
        n_e_valid=int(len(e_valid)),
        slow_motion_k=float(k) if np.isfinite(k) else None,
        acc_video_median_mm_s2=float(a_med) if np.isfinite(a_med) else None,
        acc_expected_mm_s2=a_exp if np.isfinite(a_exp) else None,
        flight_n=len(flight),
        flight_acc_min=float(np.nanmin(accs)) if len(accs) else None,
        flight_acc_max=float(np.nanmax(accs)) if len(accs) else None,
        flight_rms_median=float(np.nanmedian(rmss)) if len(rmss) else None,
        flight_rel_err_median=float(np.nanmedian(rel_err)) if len(rel_err) else None,
        ball_v_min=float(np.nanmin(vb)) if np.isfinite(vb).any() else None,
        ball_v_max=float(np.nanmax(vb)) if np.isfinite(vb).any() else None,
        table_v_min=float(min(float(r['v_table_mm_s']) for r in frames if r['v_table_mm_s'] != ''))
        if any(r['v_table_mm_s'] != '' for r in frames) else None,
        table_v_max=float(max(float(r['v_table_mm_s']) for r in frames if r['v_table_mm_s'] != ''))
        if any(r['v_table_mm_s'] != '' for r in frames) else None,
        caveats=[
            'k=16 задано пользователем; k_trajectory по свободному полёту — диагностика',
            'масштаб px/мм взят по видимому диаметру чёрного шарика (Ø10 мм)',
            'при частичном перекрытии шарика кромкой видимый радиус может быть занижен',
            'удар = минимум высоты шарика над столом (относительной координаты)',
            'кадры absent (шарика нет в кадре) в таблицу и на график не попадают',
        ],
    )
    with open(args.out, 'w') as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    print(json.dumps(out, indent=1, ensure_ascii=False))
    print('записано', args.out)


if __name__ == '__main__':
    main()
