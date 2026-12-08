"""Фиксация выбранного кандидата коридора в calib.json.

  python3 choose_candidate.py calib_v1.json --index 2
"""
import argparse
import json
import os

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
BALL_MM = 10.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('calib')
    ap.add_argument('--index', type=int, required=True,
                    help='номер кандидата из candidates_<tag>.svg (с 1)')
    ap.add_argument('--out', default=None)
    args = ap.parse_args()
    calib = json.load(open(args.calib))
    cands = calib.get('corridor_candidates', [])
    if not cands:
        raise SystemExit('в calib.json нет corridor_candidates')
    k = args.index - 1
    if not (0 <= k < len(cands)):
        raise SystemExit(f'индекс вне диапазона 1..{len(cands)}')
    c = cands[k]
    calib['ball_x'] = int(round(c['x']))
    calib['ball_r_px'] = int(c['r'])
    calib['s_px_per_mm'] = float(2.0 * c['r'] / BALL_MM)
    calib['corridor_quality'] = float(c.get('quality', np.nan))
    calib['corridor_amp_px'] = float(c.get('amp', np.nan))
    calib['corridor_phase_amp_px'] = float(c.get('phase_amp', np.nan))
    calib['corridor_contact_frac'] = float(c.get('contact', np.nan))
    calib['selected_candidate'] = args.index
    out = args.out or args.calib
    with open(out, 'w') as f:
        json.dump(calib, f, indent=1, ensure_ascii=False)
    print(f"выбран кандидат {args.index}: x={calib['ball_x']} px, r={calib['ball_r_px']} px, "
          f"s={calib['s_px_per_mm']:.2f} px/мм")
    print('записано', out)


if __name__ == '__main__':
    main()
