"""Графики и кадры с разметкой для этапа movie03.

- fig/positions_<tag>.svg — положение стола и шарика (мм и px) от времени
  видео; сверху ось реального времени t/16;
- fig/impacts_<tag>.svg — зазор gap(t), удары и e от номера удара;
- pic/track_<tag>_*.png — кадры с трекингом; при отсутствии шарика
  разметки шарика нет.
"""
import argparse
import csv
import json
import os

import cv2
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

from common import Video

HERE = os.path.dirname(os.path.abspath(__file__))
STAGE = os.path.dirname(HERE)
FIG = os.path.join(STAGE, 'fig')
PIC = os.path.join(STAGE, 'pic')
K_SLOWMO = 16.0
for p in (FIG, PIC):
    os.makedirs(p, exist_ok=True)

_ball_row = {}


def load(path):
    with open(path) as f:
        return list(csv.DictReader(f))


def fnum(v):
    return float(v) if v not in ('', None) else np.nan


def _real_axis(ax, k=K_SLOWMO):
    sec = ax.secondary_xaxis('top', functions=(lambda tv: tv / k, lambda tr: tr * k))
    sec.set_xlabel(f'реальное время, с (k={k:.0f})', fontsize=8)
    sec.tick_params(labelsize=7)


def plot_positions(calib, frames, impacts, tag):
    t = np.array([fnum(r['t_video']) for r in frames])
    yt = np.array([fnum(r['table_edge_y']) for r in frames])
    yrec = np.array([fnum(r['recess_y']) for r in frames])
    yb = np.array([fnum(r['ball_center_y']) for r in frames])
    ybb = np.array([fnum(r['ball_bottom_y']) for r in frames])
    zt = np.array([fnum(r['z_table_mm']) for r in frames])
    zc = np.array([fnum(r['z_ball_center_mm']) for r in frames])
    zb = np.array([fnum(r['z_ball_bottom_mm']) for r in frames])
    ti = np.array([fnum(im['t_video']) for im in impacts]) if impacts else np.array([])
    zti = np.array([fnum(im['z_table']) for im in impacts]) if impacts else np.array([])

    fig, axes = plt.subplots(2, 1, figsize=(11, 7.4), sharex=True)
    ax = axes[0]
    ax.plot(t, zt, color='#1f6fd1', lw=1.4, label='стол (дно выемки)')
    ax.plot(t, zc, color='#d62728', lw=1.2, label='центр шарика')
    ax.plot(t, zb, color='#ff7f0e', lw=0.9, ls='--', label='низ шарика')
    if len(ti):
        for x in ti:
            ax.axvline(x, color='#d62728', lw=0.5, alpha=0.35)
        ax.scatter(ti, zti, s=22, color='#d62728', zorder=5, label='удары')
    ax.axhline(0, color='#999', lw=0.8, ls='--')
    ax.set_ylabel('положение, мм')
    ax.set_title(f"{calib['video']} — положение от секунды видео\n"
                 f"масштаб {calib['s_px_per_mm']:.2f} px/мм, "
                 f"r={calib['ball_r_px']} px, период стола {calib['table_period_s']:.2f} с, k=16",
                 fontsize=10)
    ax.grid(True, alpha=0.3)
    ax.legend(loc='upper right', fontsize=8, ncol=4)
    _real_axis(ax)

    ax = axes[1]
    ax.plot(t, yt, color='#1f6fd1', lw=1.2, label='кромка стола')
    ax.plot(t, yrec, color='#2ca02c', lw=1.0, ls='--', label='дно выемки')
    ax.plot(t, yb, color='#d62728', lw=1.0, label='центр шарика')
    ax.plot(t, ybb, color='#ff7f0e', lw=0.8, ls=':', label='низ шарика')
    if len(ti):
        ax.scatter(ti, np.interp(ti, t, yrec), s=22, color='#d62728', zorder=5, label='удары')
    ax.set_ylabel('координата кадра, px (вниз)')
    ax.set_xlabel('время видео, с')
    ax.grid(True, alpha=0.3)
    ax.legend(loc='upper right', fontsize=8, ncol=5)
    ax.set_xlim(t[0], t[-1])
    _real_axis(ax)
    fig.tight_layout()
    svg = os.path.join(FIG, f'positions_{tag}.svg')
    png = os.path.join(PIC, f'positions_{tag}.png')
    fig.savefig(svg)
    fig.savefig(png, dpi=150)
    plt.close(fig)
    print('записано', svg)
    print('записано', png)


def plot_impacts(calib, frames, impacts, tag):
    t = np.array([fnum(r['t_video']) for r in frames])
    gap = np.array([fnum(r['gap_mm']) for r in frames])
    ti = np.array([fnum(im['t_video']) for im in impacts]) if impacts else np.array([])
    ids = np.array([int(im['id']) for im in impacts]) if impacts else np.array([])
    ee = np.array([fnum(im['e']) for im in impacts]) if impacts else np.array([])
    tr = np.array([fnum(im.get('t_real', np.nan)) for im in impacts]) if impacts else np.array([])

    fig, axes = plt.subplots(2, 1, figsize=(11, 6.8))
    ax = axes[0]
    ax.plot(t, gap, color='#1f6fd1', lw=0.9, label='зазор (низ шарика над дном)')
    ax.axhline(0, color='#333', lw=0.8)
    if len(ti):
        for x in ti:
            ax.axvline(x, color='#d62728', lw=0.6, alpha=0.4)
        ax.scatter(ti, np.zeros(len(ti)), s=26, color='#d62728', zorder=5,
                   label='удары (переход зазора через 0)')
    ax.set_ylabel('зазор, мм')
    ax.set_xlim(t[0], t[-1])
    ax.set_title(f"{calib['video']}: обоснование ударов — зазор и коэффициент восстановления\n"
                 f"удар = переход gap>0 -> gap<=0 + полёт >=2 мм до и после", fontsize=10)
    ax.grid(True, alpha=0.3)
    ax.legend(loc='upper right', fontsize=8)
    _real_axis(ax)

    ax = axes[1]
    if len(ids):
        for j, iid in enumerate(ids):
            if np.isfinite(ee[j]):
                ax.plot([iid, iid], [0.0, ee[j]], color='#1f6fd1', lw=1.6)
                ax.plot(iid, ee[j], 'o', color='#1f6fd1', ms=5)
                ax.annotate(f'{ee[j]:.2f}', (iid, ee[j]), textcoords='offset points',
                            xytext=(4, 4), fontsize=7)
            else:
                ax.plot(iid, 0, 'x', color='#999', ms=5)
        ax.axhline(0, color='#333', lw=0.8)
        ax.set_xticks(ids)
        labels = []
        for j, iid in enumerate(ids):
            labels.append(f'#{iid}\n{tr[j]:.2f} с' if np.isfinite(tr[j]) else f'#{iid}')
        ax.set_xticklabels(labels, fontsize=7)
    ax.set_xlabel('номер удара (и реальное время при k=16)')
    ax.set_ylabel('e')
    ax.set_ylim(-0.1, max(1.35, (np.nanmax(ee) + 0.1) if len(ee) else 1.0))
    ax.grid(True, alpha=0.3)
    ax.set_title(f'e от номера удара; валидных {int(np.isfinite(ee).sum())} из {len(ids)} '
                 f'(крестик — e не определён)', fontsize=9)
    fig.tight_layout()
    svg = os.path.join(FIG, f'impacts_{tag}.svg')
    png = os.path.join(PIC, f'impacts_{tag}.png')
    fig.savefig(svg)
    fig.savefig(png, dpi=150)
    plt.close(fig)
    print('записано', svg)
    print('записано', png)


def pick_frames(calib, frames, impacts, forced=None, labels=None):
    t0, t1 = calib['t0'], calib['t1']
    if forced:
        out = []
        by_frame = {int(r['frame']): r for r in frames}
        for j, k in enumerate(forced):
            row = by_frame.get(int(k))
            if row is not None:
                lab = labels[j] if labels and j < len(labels) else f'f{int(k)}'
                out.append((lab, row))
        return out[:3]
    valid = [r for r in frames if r['valid_ball'] == '1']
    chosen = []
    start = next((r for r in valid if fnum(r['t_video']) <= t0 + 2.5), valid[0] if valid else frames[0])
    chosen.append(('start', start))
    mid_t = 0.5 * (t0 + t1)
    mid = min(valid, key=lambda r: abs(fnum(r['t_video']) - mid_t)) if valid else frames[len(frames) // 2]
    chosen.append(('mid', mid))
    if impacts:
        cand = [im for im in impacts if t0 + 0.3 * (t1 - t0) <= fnum(im['t_video']) <= t1]
        if cand:
            im = cand[len(cand) // 2]
            k = int(round(fnum(im['frame'])))
            imp_frame = next((r for r in frames if int(r['frame']) >= k), None)
            if imp_frame is not None:
                chosen.append(('impact', imp_frame))
        else:
            chosen.append(('end', valid[-1] if valid else frames[-1]))
    else:
        chosen.append(('end', valid[-1] if valid else frames[-1]))
    return chosen[:3]


def annotate(video_path, calib, frames, tag, forced=None, labels=None):
    chosen = pick_frames(calib, frames, [], forced, labels)
    cap = cv2.VideoCapture(video_path)
    outputs = []
    for label, row in chosen:
        k = int(row['frame'])
        cap.set(cv2.CAP_PROP_POS_FRAMES, k)
        ok, im = cap.read()
        if not ok:
            continue
        yt = fnum(row['table_edge_y'])
        yrec = fnum(row['recess_y'])
        yb = fnum(row['ball_center_y'])
        ball = _ball_row.get(k, {})
        xb = fnum(ball.get('x', np.nan))
        rb = fnum(ball.get('r', calib['ball_r_px']))
        score = ball.get('score', '')
        source = row.get('source', '')
        gap = fnum(row['gap_mm']) if row['gap_mm'] != '' else np.nan
        present = np.isfinite(xb) and np.isfinite(yb) and source in ('visible', 'interp')
        # разметка
        cv2.line(im, (0, int(round(yt))), (im.shape[1] - 1, int(round(yt))), (255, 255, 0), 1)
        if np.isfinite(yrec):
            for xx in range(0, im.shape[1], 24):
                cv2.line(im, (xx, int(round(yrec))), (min(xx + 12, im.shape[1] - 1), int(round(yrec))),
                         (255, 0, 255), 1)
        if present:
            color = (0, 255, 0) if source == 'visible' else (0, 255, 255)
            cv2.circle(im, (int(round(xb)), int(round(yb))), int(round(rb)), color, 2)
            cv2.drawMarker(im, (int(round(xb)), int(round(yb))), (0, 0, 255),
                           cv2.MARKER_CROSS, 16, 2)
        # текст (ASCII: шрифты OpenCV без кириллицы)
        treal = fnum(row.get('t_real', np.nan))
        lines = [f'{calib["video"]}   frame {k}   t_video={fnum(row["t_video"]):.2f} s   '
                 f't_real={treal:.3f} s (k=16)',
                 (f'ball center ({xb:.1f}, {yb:.1f}) px   r={rb:.0f}   score={score}   [{source}]'
                  if present else 'ball: ABSENT (not in frame)'),
                 (f'table edge y={yt:.1f}   recess y={yrec:.1f}   gap={gap:.1f} mm'
                  if np.isfinite(gap) else f'table edge y={yt:.1f}   recess y={yrec:.1f}   gap: n/a'),
                 f'source: {source}']
        y = 24
        for line in lines:
            cv2.putText(im, line, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (0, 0, 0), 3, cv2.LINE_AA)
            cv2.putText(im, line, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (255, 255, 255), 1, cv2.LINE_AA)
            y += 20
        if present:
            half = int(max(28, 3.2 * rb))
            x0 = int(np.clip(xb - half, 0, im.shape[1] - 1))
            x1 = int(np.clip(xb + half, 1, im.shape[1]))
            y0 = int(np.clip(yb - half, 0, im.shape[0] - 1))
            y1 = int(np.clip(yb + half, 1, im.shape[0]))
            crop = im[y0:y1, x0:x1].copy()
            if crop.size:
                zoom = cv2.resize(crop, (300, 300), interpolation=cv2.INTER_NEAREST)
                zx = int(np.clip((xb - x0) * 300 / max(1, x1 - x0), 0, 299))
                zy = int(np.clip((yb - y0) * 300 / max(1, y1 - y0), 0, 299))
                zr = int(round(rb * 300 / max(1, x1 - x0)))
                cv2.circle(zoom, (zx, zy), zr, (0, 255, 0), 2)
                cv2.drawMarker(zoom, (zx, zy), (0, 0, 255), cv2.MARKER_CROSS, 20, 2)
                xoff = im.shape[1] - 322
                im[112:424, xoff:im.shape[1] - 10] = cv2.copyMakeBorder(
                    zoom, 6, 6, 6, 6, cv2.BORDER_CONSTANT, value=(255, 255, 255))
                cv2.putText(im, 'zoom x%.1f' % (300 / max(1, x1 - x0)), (xoff + 6, 106),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 2, cv2.LINE_AA)
        out = os.path.join(PIC, f'track_{tag}_{label}.png')
        cv2.imwrite(out, im)
        outputs.append(out)
        print('записано', out)
    cap.release()
    return outputs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('calib')
    ap.add_argument('--tag', required=True)
    ap.add_argument('--measurements', default=os.path.join(HERE, 'measurements.csv'))
    ap.add_argument('--impacts', default=os.path.join(HERE, 'impacts.csv'))
    ap.add_argument('--ball', default=os.path.join(HERE, 'ball.csv'))
    ap.add_argument('--frames', default=None,
                    help='принудительные кадры через запятую, например 0,216,163')
    ap.add_argument('--labels', default=None,
                    help='подписи кадров через запятую: start,mid,impact')
    args = ap.parse_args()
    calib = json.load(open(args.calib))
    frames = [r for r in load(args.measurements) if r['row_type'] == 'frame']
    impacts = load(args.impacts) if os.path.exists(args.impacts) else []
    global _ball_row
    _ball_row = {int(r['frame']): r for r in load(args.ball)}
    forced = [int(x) for x in args.frames.split(',')] if args.frames else None
    labels = args.labels.split(',') if args.labels else None
    plot_positions(calib, frames, impacts, args.tag)
    plot_impacts(calib, frames, impacts, args.tag)
    annotate(calib['video_path'], calib, frames, args.tag, forced, labels)


if __name__ == '__main__':
    main()
