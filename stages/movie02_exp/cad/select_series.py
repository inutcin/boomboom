#!/usr/bin/env python3
"""Поиск серий ударов, повторяющихся через один период стола.

Вход — `measurements.csv` этапа movie02 (или совместимый файл): строки
`row_type=impact` содержат `impact_id`, `t_video`, `phase_deg`,
`phase_cycles`, `f_inst_video_hz` и координаты.

Критерии серии:
  * не менее `--min-impacts` ударов (по умолчанию 4);
  * каждый соседний интервал — примерно один период стола:
    |dt / T_local - 1| <= `--period-tol` (по умолчанию 0.10);
  * фаза каждого удара отличается от кругового среднего фазы серии
    не более чем на `--phase-tol` градусов (по умолчанию 20).

Серия maximal — её нельзя расширить соседним ударом без нарушения
критериев. Из maximal-серий выбираются не перекрывающиеся по ударам:
сначала более длинные, затем с меньшим разбросом фазы и периода.

Результаты:
  cad/series.csv          — выбранные серии, по строке на серию;
  cad/series_impacts.csv  — удары выбранных серий;
  cad/candidates.csv      — все окна, прошедшие допуск по периоду;
  cad/near_miss.csv       — почти попавшие по фазе (20…25°);
  cad/summary.json        — сводка;
  params.csv              — параметры и ключевые числа;
  fig/coordinates_selected.svg    — полное видео, координаты;
  fig/series_zoom.svg             — увеличения выбранных серий;
  fig/selection_diagnostics.svg   — фаза и период по ударам.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import hashlib
import json
import math
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
STAGE = os.path.dirname(HERE)
DEFAULT_MEASUREMENTS = os.path.normpath(
    os.path.join(STAGE, '..', 'movie02', 'cad', 'measurements.csv')
)

EPS = 1e-9


# ---------------------------------------------------------------------------
# Данные
# ---------------------------------------------------------------------------

@dataclass
class Impact:
    idx: int
    impact_id: int
    impact_id_raw: str
    t_video: float
    phase_deg: float
    phase_cycles: float
    f_video: float
    z_table: float
    z_ball: float
    note: str


@dataclass
class Interval:
    k: int
    dt: float
    T_local: float
    ratio: float
    source: str


@dataclass
class Window:
    i: int
    j: int
    ratios: list[float]
    T_locals: list[float]
    period_ratio_mean: float
    period_ratio_min: float
    period_ratio_max: float
    period_ratio_rms: float
    phase_mean: float
    phase_max_dev: float
    phase_circ_std: float
    phase_devs: list[float]
    t_start: float
    t_end: float
    duration: float
    T_mean: float

    @property
    def n_impacts(self) -> int:
        return self.j - self.i + 1

    @property
    def n_intervals(self) -> int:
        return self.j - self.i

    @property
    def key(self) -> tuple[int, int]:
        return (self.i, self.j)


def _f(value: str) -> float:
    value = (value or '').strip()
    if value == '' or value.lower() == 'nan':
        return float('nan')
    return float(value)


def read_input(path: str) -> tuple[dict, list[Impact], float, float]:
    """Читает measurements.csv, возвращает кадры, удары, fps и длительность."""
    with open(path, newline='') as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        raise SystemExit(f'пустой файл: {path}')

    frame_rows = [r for r in rows if (r.get('row_type') or '').strip() == 'frame']
    impact_rows = [
        r for r in rows
        if (r.get('row_type') or '').strip() == 'impact'
        and (r.get('impact_id') or '').strip() != ''
    ]
    if not impact_rows:
        raise SystemExit('в файле нет строк row_type=impact с impact_id')

    frame_t = np.array([_f(r.get('t_video', '')) for r in frame_rows], float)
    frame_t = frame_t[np.isfinite(frame_t)]
    if len(frame_t) >= 2:
        fps_raw = float(1.0 / np.median(np.diff(frame_t)))
        fps = float(round(fps_raw)) if abs(fps_raw - round(fps_raw)) < 0.05 else fps_raw
        duration = float(frame_t[-1] + 1.0 / fps)
    else:
        fps = 30.0
        duration = float(max(_f(r['t_video']) for r in impact_rows) + 1.0)

    frames = {
        't': np.array([_f(r.get('t_video', '')) for r in frame_rows], float),
        'z_table': np.array([_f(r.get('z_table_mm', '')) for r in frame_rows], float),
        'z_ball': np.array([_f(r.get('z_ball_bottom_mm', '')) for r in frame_rows], float),
        'gap': np.array([_f(r.get('gap_mm', '')) for r in frame_rows], float),
    }

    impacts: list[Impact] = []
    seen: set[int] = set()
    for r in impact_rows:
        raw_id = (r.get('impact_id') or '').strip()
        try:
            iid = int(float(raw_id))
        except ValueError:
            continue
        if iid in seen:
            continue
        seen.add(iid)
        phase_deg = _f(r.get('phase_deg', ''))
        phase_cycles = _f(r.get('phase_cycles', ''))
        if not math.isfinite(phase_deg) and math.isfinite(phase_cycles):
            phase_deg = (phase_cycles * 360.0) % 360.0
        if not math.isfinite(phase_deg):
            raise SystemExit(
                f'у удара {raw_id} нет phase_deg/phase_cycles; '
                'нужен файл с фазой стола'
            )
        impacts.append(Impact(
            idx=0,
            impact_id=iid,
            impact_id_raw=raw_id,
            t_video=_f(r.get('t_video', '')),
            phase_deg=phase_deg % 360.0,
            phase_cycles=phase_cycles,
            f_video=_f(r.get('f_inst_video_hz', '')),
            z_table=_f(r.get('z_table_mm', '')),
            z_ball=_f(r.get('z_ball_bottom_mm', '')),
            note=(r.get('note') or '').strip(),
        ))

    impacts.sort(key=lambda x: x.t_video)
    for k, im in enumerate(impacts):
        im.idx = k
    return frames, impacts, fps, duration


# ---------------------------------------------------------------------------
# Геометрия отбора
# ---------------------------------------------------------------------------

def circular_stats(phases: Iterable[float]) -> tuple[float, float, float, list[float]]:
    """Круговое среднее, максимальное отклонение, круговое СКО, отклонения."""
    arr = np.asarray(list(phases), dtype=float)
    if arr.size == 0:
        return 0.0, 0.0, 0.0, []
    z = np.exp(1j * np.radians(arr))
    m = z.mean()
    R = float(abs(m))
    R = min(max(R, 1e-15), 1.0)
    mean = math.degrees(math.atan2(m.imag, m.real)) % 360.0
    dev = ((arr - mean + 180.0) % 360.0) - 180.0
    max_dev = float(np.max(np.abs(dev)))
    circ_std = math.degrees(math.sqrt(-2.0 * math.log(R))) if R < 1.0 else 0.0
    return mean, max_dev, circ_std, [float(x) for x in dev]


def build_intervals(impacts: list[Impact]) -> list[Interval]:
    out: list[Interval] = []
    for k in range(len(impacts) - 1):
        a, b = impacts[k], impacts[k + 1]
        dt = b.t_video - a.t_video
        if a.f_video > 0 and b.f_video > 0 and math.isfinite(a.f_video) and math.isfinite(b.f_video):
            T = 0.5 * (1.0 / a.f_video + 1.0 / b.f_video)
            ratio = dt / T
            source = 'f_inst'
        else:
            dphi = b.phase_cycles - a.phase_cycles
            if math.isfinite(dphi) and dphi > 0:
                T = dt / dphi
                ratio = 1.0
                source = 'phase_cycles'
            else:
                T = float('nan')
                ratio = float('nan')
                source = 'missing'
        out.append(Interval(k=k, dt=dt, T_local=T, ratio=ratio, source=source))
    return out


def period_runs(intervals: list[Interval], tol: float) -> tuple[list[tuple[int, int]], list[bool]]:
    valid = [
        math.isfinite(iv.ratio) and abs(iv.ratio - 1.0) <= tol + EPS
        for iv in intervals
    ]
    runs: list[tuple[int, int]] = []
    i = 0
    n = len(valid)
    while i < n:
        if not valid[i]:
            i += 1
            continue
        j = i
        while j < n and valid[j]:
            j += 1
        runs.append((i, j))  # impacts i..j включительно
        i = j + 1
    return runs, valid


def make_window(impacts: list[Impact], intervals: list[Interval], i: int, j: int) -> Window:
    ivs = intervals[i:j]
    ratios = [iv.ratio for iv in ivs]
    Tloc = [iv.T_local for iv in ivs]
    phase_mean, phase_max_dev, phase_circ_std, phase_devs = circular_stats(
        im.phase_deg for im in impacts[i:j + 1]
    )
    T_mean = float(np.mean(Tloc)) if Tloc and all(math.isfinite(x) for x in Tloc) else float('nan')
    ratio_arr = np.asarray(ratios, float)
    finite = ratio_arr[np.isfinite(ratio_arr)]
    if finite.size:
        pr_mean = float(np.mean(finite))
        pr_min = float(np.min(finite))
        pr_max = float(np.max(finite))
        pr_rms = float(np.sqrt(np.mean((finite - 1.0) ** 2)))
    else:
        pr_mean = pr_min = pr_max = pr_rms = float('nan')
    return Window(
        i=i, j=j,
        ratios=ratios, T_locals=Tloc,
        period_ratio_mean=pr_mean,
        period_ratio_min=pr_min,
        period_ratio_max=pr_max,
        period_ratio_rms=pr_rms,
        phase_mean=phase_mean,
        phase_max_dev=phase_max_dev,
        phase_circ_std=phase_circ_std,
        phase_devs=phase_devs,
        t_start=impacts[i].t_video,
        t_end=impacts[j].t_video,
        duration=impacts[j].t_video - impacts[i].t_video,
        T_mean=T_mean,
    )


def maximal_subset(windows: list[Window], predicate: Callable[[Window], bool]) -> list[Window]:
    """Оставляет окна, которые нельзя расширить внутри подмножества predicate."""
    sub = [w for w in windows if predicate(w)]
    if not sub:
        return []
    max_end: dict[int, int] = {}
    for w in sub:
        max_end[w.i] = max(max_end.get(w.i, -1), w.j)
    starts = sorted(max_end)
    prefix: dict[int, int] = {}
    cur = -1
    for s in starts:
        cur = max(cur, max_end[s])
        prefix[s] = cur

    out: list[Window] = []
    for w in sub:
        # окно не должно быть короче другого окна с тем же началом
        if max_end[w.i] > w.j:
            continue
        # и не должно содержаться в окне с более ранним началом
        pos = bisect.bisect_left(starts, w.i) - 1
        if pos >= 0 and prefix[starts[pos]] >= w.j:
            continue
        out.append(w)
    return out


def rank_key(w: Window) -> tuple:
    """Сначала длинные серии, затем точные по фазе и периоду."""
    return (
        -w.n_impacts,
        round(w.phase_max_dev, 6),
        round(w.period_ratio_rms, 6),
        -round(w.duration, 6),
        w.t_start,
    )


def select_non_overlapping(maximal: list[Window]) -> list[Window]:
    chosen: list[Window] = []
    for w in sorted(maximal, key=rank_key):
        if all(w.j < c.i or w.i > c.j for c in chosen):
            chosen.append(w)
    return sorted(chosen, key=rank_key)


def build_checks(
    impacts: list[Impact],
    intervals: list[Interval],
    selected: list[Window],
    max_valid: list[Window],
    near: list[Window],
    params: dict,
) -> list[dict]:
    """Независимые проверки выбранных серий по исходным строкам ударов."""
    checks: list[dict] = []

    ids = [im.impact_id for im in impacts]
    checks.append({
        'name': 'impact_ids_unique',
        'status': 'OK' if len(ids) == len(set(ids)) else 'FAIL',
        'detail': f'{len(ids)} ударов, уникальных {len(set(ids))}',
    })

    bad = [
        im.impact_id for im in impacts
        if not (math.isfinite(im.t_video) and math.isfinite(im.phase_deg))
    ]
    bad_f = [
        impacts[k].impact_id
        for w in selected for k in range(w.i, w.j + 1)
        if not (math.isfinite(impacts[k].f_video) and impacts[k].f_video > 0)
    ]
    checks.append({
        'name': 'impact_fields_finite',
        'status': 'OK' if not bad and not bad_f else 'FAIL',
        'detail': ('t_video и phase_deg заполнены; f_inst есть у всех ударов серий'
                   if not bad and not bad_f
                   else f'проблемные удары: {bad or bad_f}'),
    })

    flat = [k for w in selected for k in range(w.i, w.j + 1)]
    checks.append({
        'name': 'selected_impacts_disjoint',
        'status': 'OK' if len(flat) == len(set(flat)) else 'FAIL',
        'detail': f'{len(flat)} ударов в {len(selected)} сериях; '
                  + ('пересечений нет' if len(flat) == len(set(flat)) else 'есть пересечения'),
    })

    max_keys = {w.key for w in max_valid}
    checks.append({
        'name': 'selected_are_maximal',
        'status': 'OK' if all(w.key in max_keys for w in selected) else 'FAIL',
        'detail': f'{len(selected)} из {len(max_valid)} maximal-окон',
    })

    phase_ok = True
    period_ok = True
    for w in selected:
        _, max_dev, _, _ = circular_stats(impacts[k].phase_deg for k in range(w.i, w.j + 1))
        if abs(max_dev - w.phase_max_dev) > 1e-9 or max_dev > params['phase_tol'] + EPS:
            phase_ok = False
        for k in range(w.i, w.j):
            iv = intervals[k]
            if abs(iv.ratio - 1.0) > params['period_tol'] + EPS:
                period_ok = False
    checks.append({
        'name': 'phase_within_tolerance',
        'status': 'OK' if phase_ok else 'FAIL',
        'detail': f"макс. отклонение ≤ {params['phase_tol']:.1f}° для всех серий"
                  if phase_ok else 'есть серия вне допуска фазы',
    })
    checks.append({
        'name': 'period_within_tolerance',
        'status': 'OK' if period_ok else 'FAIL',
        'detail': f"|dt/T_local−1| ≤ {params['period_tol']:.2f} для всех интервалов"
                  if period_ok else 'есть интервал вне допуска периода',
    })

    near_ok = all(
        params['phase_tol'] + EPS < w.phase_max_dev <= params['near_phase_max'] + EPS
        for w in near
    )
    checks.append({
        'name': 'near_miss_range',
        'status': 'OK' if near_ok else 'FAIL',
        'detail': f"{len(near)} near-miss в диапазоне "
                  f"{params['phase_tol']:.0f}…{params['near_phase_max']:.0f}°",
    })
    return checks


# ---------------------------------------------------------------------------
# Запись таблиц
# ---------------------------------------------------------------------------

def _num(x: Optional[float], nd: int = 6) -> str:
    if x is None:
        return ''
    if isinstance(x, (int, np.integer)):
        return str(int(x))
    x = float(x)
    if not math.isfinite(x):
        return ''
    return f'{x:.{nd}f}'


def _ids(impacts: list[Impact], i: int, j: int) -> str:
    return ';'.join(str(im.impact_id) for im in impacts[i:j + 1])


def write_csv(path: str, fields: list[str], rows: list[dict]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', newline='') as fh:
        wr = csv.DictWriter(fh, fieldnames=fields, lineterminator='\n')
        wr.writeheader()
        for row in rows:
            wr.writerow({k: row.get(k, '') for k in fields})


def write_outputs(
    outdir: str,
    source_path: str,
    source_sha: str,
    params: dict,
    impacts: list[Impact],
    intervals: list[Interval],
    windows: list[Window],
    max_valid: list[Window],
    selected: list[Window],
    near: list[Window],
    runs: list[tuple[int, int]],
    valid_links: list[bool],
    checks: list[dict],
    duration: float,
    fps: float,
) -> None:
    cad = os.path.join(outdir, 'cad')
    os.makedirs(cad, exist_ok=True)

    series_rows: list[dict] = []
    series_imp_rows: list[dict] = []
    series_ids: dict[tuple[int, int], str] = {}
    sl = float(params['slow_motion'])

    for rank, w in enumerate(selected, 1):
        sid = f'S{rank}'
        series_ids[w.key] = sid
        series_rows.append({
            'rank': rank,
            'series_id': sid,
            'impact_ids': _ids(impacts, w.i, w.j),
            'first_impact': impacts[w.i].impact_id,
            'last_impact': impacts[w.j].impact_id,
            'n_impacts': w.n_impacts,
            'n_intervals': w.n_intervals,
            't_start_video_s': _num(w.t_start, 5),
            't_end_video_s': _num(w.t_end, 5),
            'duration_video_s': _num(w.duration, 5),
            'T_mean_video_s': _num(w.T_mean, 6),
            'f_mean_video_hz': _num(1.0 / w.T_mean, 6),
            'phase_mean_deg': _num(w.phase_mean, 3),
            'phase_max_dev_deg': _num(w.phase_max_dev, 3),
            'phase_circ_std_deg': _num(w.phase_circ_std, 3),
            'period_ratio_mean': _num(w.period_ratio_mean, 5),
            'period_ratio_min': _num(w.period_ratio_min, 5),
            'period_ratio_max': _num(w.period_ratio_max, 5),
            'period_ratio_rms': _num(w.period_ratio_rms, 5),
            't_start_real_s': _num(w.t_start / sl, 6),
            't_end_real_s': _num(w.t_end / sl, 6),
            'duration_real_s': _num(w.duration / sl, 6),
            'T_mean_real_s': _num(w.T_mean / sl, 6),
            'f_mean_real_hz': _num(sl / w.T_mean, 4),
            'note': 'все интервалы 1T; фаза в допуске',
        })

        for order, k in enumerate(range(w.i, w.j + 1), 1):
            im = impacts[k]
            prev = intervals[k - 1] if k > w.i else None
            series_imp_rows.append({
                'series_id': sid,
                'rank': rank,
                'order': order,
                'impact_id': im.impact_id,
                't_video_s': _num(im.t_video, 5),
                't_real_s': _num(im.t_video / sl, 6),
                'phase_deg': _num(im.phase_deg, 3),
                'phase_cycles': _num(im.phase_cycles, 5),
                'phase_dev_deg': _num(w.phase_devs[order - 1], 3),
                'f_inst_video_hz': _num(im.f_video, 4),
                'T_local_video_s': _num(1.0 / im.f_video if im.f_video > 0 else float('nan'), 6),
                'dt_prev_video_s': _num(prev.dt, 5) if prev else '',
                'T_prev_video_s': _num(prev.T_local, 6) if prev else '',
                'period_ratio_prev': _num(prev.ratio, 5) if prev else '',
                'z_table_mm': _num(im.z_table, 3),
                'z_ball_bottom_mm': _num(im.z_ball, 3),
                'impact_note': im.note,
            })

    series_fields = [
        'rank', 'series_id', 'impact_ids', 'first_impact', 'last_impact',
        'n_impacts', 'n_intervals',
        't_start_video_s', 't_end_video_s', 'duration_video_s',
        'T_mean_video_s', 'f_mean_video_hz',
        'phase_mean_deg', 'phase_max_dev_deg', 'phase_circ_std_deg',
        'period_ratio_mean', 'period_ratio_min', 'period_ratio_max', 'period_ratio_rms',
        't_start_real_s', 't_end_real_s', 'duration_real_s',
        'T_mean_real_s', 'f_mean_real_hz', 'note',
    ]
    write_csv(os.path.join(cad, 'series.csv'), series_fields, series_rows)

    impact_fields = [
        'series_id', 'rank', 'order', 'impact_id', 't_video_s', 't_real_s',
        'phase_deg', 'phase_cycles', 'phase_dev_deg',
        'f_inst_video_hz', 'T_local_video_s',
        'dt_prev_video_s', 'T_prev_video_s', 'period_ratio_prev',
        'z_table_mm', 'z_ball_bottom_mm', 'impact_note',
    ]
    write_csv(os.path.join(cad, 'series_impacts.csv'), impact_fields, series_imp_rows)

    # Все окна, прошедшие допуск по периоду.
    selected_keys = {w.key for w in selected}
    max_valid_keys = {w.key for w in max_valid}
    near_keys = {w.key for w in near}

    def overlap_ids(w: Window) -> str:
        out = []
        for s in selected:
            sid = series_ids[s.key]
            if not (w.j < s.i or w.i > s.j):
                out.append(sid)
        return ';'.join(out)

    candidate_rows: list[dict] = []
    for w in sorted(windows, key=lambda x: (x.i, x.j)):
        phase_ok = w.phase_max_dev <= params['phase_tol'] + EPS
        if w.key in selected_keys:
            status = 'selected'
        elif w.key in max_valid_keys:
            status = 'maximal_skipped_overlap'
        elif phase_ok:
            status = 'phase_ok_not_maximal'
        elif w.key in near_keys:
            status = 'near_miss'
        else:
            status = 'phase_fail'
        candidate_rows.append({
            'start_impact': impacts[w.i].impact_id,
            'end_impact': impacts[w.j].impact_id,
            'impact_ids': _ids(impacts, w.i, w.j),
            'n_impacts': w.n_impacts,
            't_start_video_s': _num(w.t_start, 5),
            't_end_video_s': _num(w.t_end, 5),
            'duration_video_s': _num(w.duration, 5),
            'T_mean_video_s': _num(w.T_mean, 6),
            'phase_mean_deg': _num(w.phase_mean, 3),
            'phase_max_dev_deg': _num(w.phase_max_dev, 3),
            'phase_circ_std_deg': _num(w.phase_circ_std, 3),
            'period_ratio_min': _num(w.period_ratio_min, 5),
            'period_ratio_max': _num(w.period_ratio_max, 5),
            'period_ratio_rms': _num(w.period_ratio_rms, 5),
            'maximal_valid': int(w.key in max_valid_keys),
            'near_miss': int(w.key in near_keys),
            'selected': int(w.key in selected_keys),
            'status': status,
            'overlap_with': overlap_ids(w) if status == 'maximal_skipped_overlap' else '',
        })
    cand_fields = [
        'start_impact', 'end_impact', 'impact_ids', 'n_impacts',
        't_start_video_s', 't_end_video_s', 'duration_video_s',
        'T_mean_video_s', 'phase_mean_deg', 'phase_max_dev_deg', 'phase_circ_std_deg',
        'period_ratio_min', 'period_ratio_max', 'period_ratio_rms',
        'maximal_valid', 'near_miss', 'selected', 'status', 'overlap_with',
    ]
    write_csv(os.path.join(cad, 'candidates.csv'), cand_fields, candidate_rows)

    near_rows: list[dict] = []
    for w in sorted(near, key=rank_key):
        near_rows.append({
            'start_impact': impacts[w.i].impact_id,
            'end_impact': impacts[w.j].impact_id,
            'impact_ids': _ids(impacts, w.i, w.j),
            'n_impacts': w.n_impacts,
            't_start_video_s': _num(w.t_start, 5),
            't_end_video_s': _num(w.t_end, 5),
            'phase_mean_deg': _num(w.phase_mean, 3),
            'phase_max_dev_deg': _num(w.phase_max_dev, 3),
            'phase_excess_deg': _num(w.phase_max_dev - params['phase_tol'], 3),
            'period_ratio_min': _num(w.period_ratio_min, 5),
            'period_ratio_max': _num(w.period_ratio_max, 5),
            'period_ratio_rms': _num(w.period_ratio_rms, 5),
            'reason': (
                f"фаза {w.phase_max_dev:.3f}° > {params['phase_tol']:.1f}° "
                f"на {w.phase_max_dev - params['phase_tol']:.3f}°; "
                'интервалы в допуске 1T'
            ),
        })
    near_fields = [
        'start_impact', 'end_impact', 'impact_ids', 'n_impacts',
        't_start_video_s', 't_end_video_s',
        'phase_mean_deg', 'phase_max_dev_deg', 'phase_excess_deg',
        'period_ratio_min', 'period_ratio_max', 'period_ratio_rms', 'reason',
    ]
    write_csv(os.path.join(cad, 'near_miss.csv'), near_fields, near_rows)

    # params.csv
    params_path = os.path.join(outdir, 'params.csv')
    param_rows: list[dict] = [
        ('measurements', source_path, '—', 'вход', 'movie02/cad/measurements.csv'),
        ('measurements_sha256', source_sha, '—', 'sha256', 'контроль входных данных'),
        ('fps', _num(fps, 6), 'кадр/с', 'ffprobe/кадры', 'нативное видео'),
        ('duration_video', _num(duration, 6), 'с', 'последний кадр', 'полная длительность'),
        ('slow_motion', _num(params['slow_motion'], 6), '×', 'пользователь', '480 fps → 30 fps'),
        ('min_impacts', params['min_impacts'], 'шт', 'пользователь', 'минимум ударов в серии'),
        ('period_tol', params['period_tol'], '—', 'пользователь', 'допуск dt/T_local'),
        ('phase_tol', params['phase_tol'], '°', 'пользователь', 'макс. отклонение от кругового среднего'),
        ('near_phase_max', params['near_phase_max'], '°', 'пользователь', 'граница near-miss по фазе'),
        ('impact_count', len(impacts), 'шт', 'вход', 'все удары'),
        ('interval_count', len(intervals), 'шт', 'вход', 'все интервалы'),
        ('period_valid_intervals', sum(valid_links), 'шт', 'расчёт', '|dt/T-1| ≤ period_tol'),
        ('period_runs', len(runs), 'шт', 'расчёт', 'непрерывные цепочки 1T'),
        ('candidate_windows', len(windows), 'шт', 'расчёт', 'окна ≥ min_impacts'),
        ('maximal_valid_windows', len(max_valid), 'шт', 'расчёт', 'нерасширяемые серии'),
        ('selected_series', len(selected), 'шт', 'расчёт', 'без пересечений по ударам'),
        ('near_miss_series', len(near), 'шт', 'расчёт', '20…25° по фазе'),
    ]
    for rank, w in enumerate(selected, 1):
        param_rows.append((
            f'series_{rank}_impacts',
            ', '.join(str(impacts[k].impact_id) for k in range(w.i, w.j + 1)),
            '—', 'расчёт',
            f"S{rank}: {w.n_impacts} удара, фаза {w.phase_mean:.1f}° ± {w.phase_max_dev:.1f}°",
        ))
    with open(params_path, 'w', newline='') as fh:
        wr = csv.writer(fh, delimiter=';', lineterminator='\n')
        wr.writerow(['Параметр', 'Значение', 'Ед.', 'Источник', 'Примечание'])
        for row in param_rows:
            wr.writerow(row)

    # summary.json
    def series_dict(rank: int, w: Window) -> dict:
        return {
            'rank': rank,
            'series_id': f'S{rank}',
            'impact_ids': [impacts[k].impact_id for k in range(w.i, w.j + 1)],
            'n_impacts': w.n_impacts,
            'n_intervals': w.n_intervals,
            't_start_video_s': w.t_start,
            't_end_video_s': w.t_end,
            'duration_video_s': w.duration,
            'T_mean_video_s': w.T_mean,
            'f_mean_video_hz': 1.0 / w.T_mean,
            'phase_mean_deg': w.phase_mean,
            'phase_max_dev_deg': w.phase_max_dev,
            'phase_circ_std_deg': w.phase_circ_std,
            'period_ratio_min': w.period_ratio_min,
            'period_ratio_max': w.period_ratio_max,
            'period_ratio_rms': w.period_ratio_rms,
            't_start_real_s': w.t_start / sl,
            't_end_real_s': w.t_end / sl,
            'T_mean_real_s': w.T_mean / sl,
            'f_mean_real_hz': sl / w.T_mean,
        }

    summary = {
        'generated_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'source': {
            'path': source_path,
            'sha256': source_sha,
            'fps': fps,
            'duration_video_s': duration,
            'n_impacts': len(impacts),
            'n_intervals': len(intervals),
        },
        'parameters': {
            'min_impacts': params['min_impacts'],
            'period_tol': params['period_tol'],
            'phase_tol': params['phase_tol'],
            'near_phase_max': params['near_phase_max'],
            'slow_motion': params['slow_motion'],
            'phase_zero': 'переход стола снизу вверх через среднее положение',
        },
        'selection': {
            'period_valid_intervals': sum(valid_links),
            'period_runs': len(runs),
            'candidate_windows': len(windows),
            'maximal_valid_windows': len(max_valid),
            'selected_series': len(selected),
            'near_miss_series': len(near),
        },
        'checks': checks,
        'series': [series_dict(rank, w) for rank, w in enumerate(selected, 1)],
        'near_miss': [
            {
                'impact_ids': [impacts[k].impact_id for k in range(w.i, w.j + 1)],
                'n_impacts': w.n_impacts,
                't_start_video_s': w.t_start,
                't_end_video_s': w.t_end,
                'phase_mean_deg': w.phase_mean,
                'phase_max_dev_deg': w.phase_max_dev,
                'phase_excess_deg': w.phase_max_dev - params['phase_tol'],
                'period_ratio_min': w.period_ratio_min,
                'period_ratio_max': w.period_ratio_max,
            }
            for w in sorted(near, key=rank_key)
        ],
        'notes': [
            'Отбор выполнен по видео-времени; реальное время получено делением на slow_motion.',
            'T_local — среднее из 1/f_inst_video_hz на концах интервала.',
            'Фаза проверяется как максимальное отклонение от кругового среднего фазы серии.',
            'maximal — окно нельзя расширить соседним ударом без нарушения допусков.',
            'Из maximal-окон выбираются не пересекающиеся по ударам в порядке ранга.',
        ],
    }
    with open(os.path.join(cad, 'summary.json'), 'w') as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2, allow_nan=False)
        fh.write('\n')

    # Короткий автоматический отчёт рядом с CSV.
    md: list[str] = []
    md.append('# Автоматический отчёт отбора серий')
    md.append('')
    md.append(f"Вход: `{source_path}`  ")
    md.append(f"Ударов: **{len(impacts)}**, интервалов: **{len(intervals)}**; "
              f"1T-интервалов: **{sum(valid_links)}**, цепочек: **{len(runs)}**.")
    md.append('')
    md.append('## Параметры')
    md.append('')
    md.append(f"- минимум ударов: **{params['min_impacts']}**;")
    md.append(f"- допуск периода: **±{100 * params['period_tol']:.0f} %**;")
    md.append(f"- допуск фазы: **±{params['phase_tol']:.0f}°** от кругового среднего;")
    md.append(f"- замедление: **{params['slow_motion']:.0f}×**;")
    md.append(f"- near-miss: **{params['phase_tol']:.0f}…{params['near_phase_max']:.0f}°**.")
    md.append('')
    md.append('## Выбранные серии')
    md.append('')
    md.append('| Ранг | Удары | n | t видео, с | T видео, с | T реально, с | f реально, Гц | Фаза | Макс. откл. |')
    md.append('|---:|---|---:|---:|---:|---:|---:|---:|---:|')
    for r in series_rows:
        md.append(
            f"| {r['rank']} | {r['impact_ids'].replace(';', ', ')} | {r['n_impacts']} | "
            f"{r['t_start_video_s']}…{r['t_end_video_s']} | {r['T_mean_video_s']} | "
            f"{r['T_mean_real_s']} | {r['f_mean_real_hz']} | {r['phase_mean_deg']}° | "
            f"{r['phase_max_dev_deg']}° |"
        )
    if not series_rows:
        md.append('| — | серий нет | — | — | — | — | — | — | — |')
    md.append('')
    md.append('## Near-miss')
    md.append('')
    if near_rows:
        for r in near_rows:
            md.append(f"- удары {r['impact_ids'].replace(';', ', ')}: "
                      f"фаза {r['phase_mean_deg']}° ± {r['phase_max_dev_deg']}° "
                      f"(+{r['phase_excess_deg']}° к допуску), "
                      f"`dt/T` = {r['period_ratio_min']}…{r['period_ratio_max']}.")
    else:
        md.append('- нет.')
    md.append('')
    md.append('## Проверки')
    md.append('')
    md.append('| Проверка | Статус | Детали |')
    md.append('|---|---|---|')
    for c in checks:
        md.append(f"| `{c['name']}` | {c['status']} | {c['detail']} |")
    md.append('')
    with open(os.path.join(cad, 'selection_report.md'), 'w') as fh:
        fh.write('\n'.join(md))


# ---------------------------------------------------------------------------
# SVG
# ---------------------------------------------------------------------------

SERIES_COLORS = ['#ff7f0e', '#9467bd', '#17becf', '#8c564b', '#e377c2', '#7f7f7f']
COL_TABLE = '#2ca02c'
COL_BALL = '#1f77b4'
COL_IMPACT = '#d62728'


def _time_ticks(duration: float, step: float = 20.0) -> list[float]:
    ticks = list(np.arange(0.0, duration, step))
    if not ticks or duration - ticks[-1] > 0.25 * step:
        ticks.append(duration)
    return ticks


def _head(w: int, h: int) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<style>text{font-family:"DejaVu Sans",Arial,sans-serif;fill:#222} .bg{fill:#fff}</style>',
        f'<rect width="100%" height="100%" class="bg"/>',
    ]


def _save(path: str, out: list[str]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as fh:
        fh.write('\n'.join(out))


def _axis(
    x0: float, y0: float, x1: float, y1: float,
    xmin: float, xmax: float, ymin: float, ymax: float,
    title: str, xlab: str, ylab: str,
    xticks: Optional[Iterable[float]] = None,
    yticks: Optional[Iterable[float]] = None,
    xfmt: str = '{:.0f}', yfmt: str = '{:.0f}',
) -> tuple[list[str], Callable[[float], float], Callable[[float], float]]:
    out = [f'<rect x="{x0}" y="{y0}" width="{x1-x0}" height="{y1-y0}" fill="#fff" stroke="#333"/>']
    X = lambda v: x0 + (v - xmin) / (xmax - xmin) * (x1 - x0)  # noqa: E731
    Y = lambda v: y1 - (v - ymin) / (ymax - ymin) * (y1 - y0)  # noqa: E731
    if xticks is None:
        xticks = np.linspace(xmin, xmax, 9)
    if yticks is None:
        yticks = np.linspace(ymin, ymax, 7)
    for v in xticks:
        if v < xmin - EPS or v > xmax + EPS:
            continue
        x = X(v)
        out.append(f'<line x1="{x:.1f}" y1="{y0}" x2="{x:.1f}" y2="{y1}" stroke="#e8e8e8"/>')
        out.append(f'<text x="{x:.1f}" y="{y1+16}" font-size="11" text-anchor="middle">{xfmt.format(v)}</text>')
    for v in yticks:
        if v < ymin - EPS or v > ymax + EPS:
            continue
        y = Y(v)
        out.append(f'<line x1="{x0}" y1="{y:.1f}" x2="{x1}" y2="{y:.1f}" stroke="#e8e8e8"/>')
        out.append(f'<text x="{x0-6}" y="{y+4:.1f}" font-size="11" text-anchor="end">{yfmt.format(v)}</text>')
    out.append(f'<text x="{(x0+x1)/2:.1f}" y="{y1+34}" font-size="12" text-anchor="middle">{xlab}</text>')
    out.append(f'<text x="{x0-45}" y="{(y0+y1)/2:.1f}" font-size="12" text-anchor="middle" '
               f'transform="rotate(-90 {x0-45} {(y0+y1)/2:.1f})">{ylab}</text>')
    out.append(f'<text x="{x0}" y="{y0-8}" font-size="13" font-weight="bold">{title}</text>')
    return out, X, Y


def _polyline(
    x: np.ndarray, y: np.ndarray,
    X: Callable[[float], float], Y: Callable[[float], float],
    color: str, width: float = 1.2,
) -> str:
    pts = []
    for a, b in zip(x, y):
        if math.isfinite(a) and math.isfinite(b):
            pts.append(f'{X(a):.1f},{Y(b):.1f}')
    if not pts:
        return ''
    return f'<polyline points="{" ".join(pts)}" fill="none" stroke="{color}" stroke-width="{width}"/>'


def _diamond(x: float, y: float, r: float, fill: str, stroke: str = '#222', sw: float = 0.8) -> str:
    return (
        f'<path d="M {x:.1f} {y-r:.1f} L {x+r:.1f} {y:.1f} '
        f'L {x:.1f} {y+r:.1f} L {x-r:.1f} {y:.1f} Z" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>'
    )


def _legend_item(out: list[str], x: float, y: float, color: str, label: str,
                 kind: str = 'line', width: float = 2.0) -> None:
    if kind == 'line':
        out.append(f'<line x1="{x}" y1="{y}" x2="{x+34}" y2="{y}" stroke="{color}" stroke-width="{width}"/>')
    elif kind == 'dot':
        out.append(f'<circle cx="{x+17}" cy="{y}" r="3" fill="{color}"/>')
    elif kind == 'diamond':
        out.append(_diamond(x + 17, y, 4.2, color))
    out.append(f'<text x="{x+40}" y="{y+4}" font-size="12">{label}</text>')


def plot_coordinates(
    path: str,
    frames: dict,
    impacts: list[Impact],
    selected: list[Window],
    duration: float,
    fps: float,
    slow_motion: float,
) -> None:
    W, H = 1500, 840
    out = _head(W, H)
    out.append('<text x="40" y="28" font-size="18" font-weight="bold">movie02_exp: выбранные серии ударов</text>')
    out.append(
        f'<text x="40" y="48" font-size="12">полное время видео {duration:.2f} с; '
        f'30 fps; координаты нижней точки шарика и дна выемки; '
        f'реальное время = видео / {slow_motion:.0f}</text>'
    )

    s, X, Y = _axis(
        100, 88, 1460, 430, 0, duration, -20, 40,
        'Координаты нижней точки шарика и дна выемки',
        't, с (видео)', 'Z, мм',
        xticks=_time_ticks(duration), yticks=np.arange(-20, 41, 10),
    )
    out.extend(s)

    # фоновые полосы серий
    for rank, w in enumerate(selected, 1):
        color = SERIES_COLORS[(rank - 1) % len(SERIES_COLORS)]
        xa, xb = X(w.t_start), X(w.t_end)
        out.append(
            f'<rect x="{xa:.1f}" y="88" width="{max(xb-xa, 3):.1f}" height="342" '
            f'fill="{color}" opacity="0.10"/>'
        )
        out.append(
            f'<text x="{(xa+xb)/2:.1f}" y="102" font-size="12" font-weight="bold" '
            f'text-anchor="middle" fill="{color}">S{rank}</text>'
        )

    out.append(_polyline(frames['t'], frames['z_table'], X, Y, COL_TABLE, 1.0))
    out.append(_polyline(frames['t'], frames['z_ball'], X, Y, COL_BALL, 0.9))

    for im in impacts:
        if math.isfinite(im.z_table):
            out.append(f'<circle cx="{X(im.t_video):.1f}" cy="{Y(im.z_table):.1f}" '
                       f'r="1.6" fill="{COL_IMPACT}" opacity="0.75"/>')

    for rank, w in enumerate(selected, 1):
        color = SERIES_COLORS[(rank - 1) % len(SERIES_COLORS)]
        for k in range(w.i, w.j + 1):
            im = impacts[k]
            out.append(_diamond(X(im.t_video), Y(im.z_table), 4.4, color))
            out.append(f'<text x="{X(im.t_video):.1f}" y="{Y(im.z_table)-8:.1f}" '
                       f'font-size="9" text-anchor="middle" fill="{color}">{im.impact_id}</text>')

    _legend_item(out, 1140, 70, COL_TABLE, 'стол (дно выемки)')
    _legend_item(out, 1140, 86, COL_BALL, 'шарик (низ)')
    _legend_item(out, 1140, 102, COL_IMPACT, 'все удары', 'dot')
    for rank in range(len(selected)):
        _legend_item(out, 1140, 118 + 16 * rank, SERIES_COLORS[rank % len(SERIES_COLORS)],
                     f'S{rank+1}', 'diamond')

    s2, X2, Y2 = _axis(
        100, 520, 1460, 760, 0, duration, -5, 50,
        'Зазор шарик — дно выемки', 't, с (видео)', 'gap, мм',
        xticks=_time_ticks(duration), yticks=np.arange(0, 51, 10),
    )
    out.extend(s2)
    out.append(_polyline(frames['t'], frames['gap'], X2, Y2, '#8c564b', 0.9))
    for im in impacts:
        out.append(f'<circle cx="{X2(im.t_video):.1f}" cy="{Y2(0):.1f}" r="1.6" '
                   f'fill="{COL_IMPACT}" opacity="0.75"/>')
    for rank, w in enumerate(selected, 1):
        color = SERIES_COLORS[(rank - 1) % len(SERIES_COLORS)]
        for k in range(w.i, w.j + 1):
            im = impacts[k]
            out.append(_diamond(X2(im.t_video), Y2(0), 4.0, color))

    out.append('</svg>')
    _save(path, out)


def plot_zoom(
    path: str,
    frames: dict,
    impacts: list[Impact],
    selected: list[Window],
    slow_motion: float,
) -> None:
    W, H = 1500, 780
    out = _head(W, H)
    out.append('<text x="40" y="28" font-size="18" font-weight="bold">movie02_exp: увеличения выбранных серий</text>')
    out.append('<text x="40" y="48" font-size="12">'
               'вертикальные линии — все удары; цветные — удары серии; подписи — impact_id</text>')

    _legend_item(out, 1080, 42, COL_TABLE, 'стол')
    _legend_item(out, 1080, 58, COL_BALL, 'шарик')
    _legend_item(out, 1200, 42, COL_IMPACT, 'удар', 'dot')
    _legend_item(out, 1200, 58, SERIES_COLORS[0], 'серия', 'diamond')

    for rank, w in enumerate(selected, 1):
        color = SERIES_COLORS[(rank - 1) % len(SERIES_COLORS)]
        pad = max(1.0, 0.8 * w.T_mean)
        x0 = max(0.0, w.t_start - pad)
        x1 = min(float(frames['t'][-1]) if len(frames['t']) else w.t_end + pad, w.t_end + pad)
        y0 = 100 + (rank - 1) * 220
        y1 = y0 + 165
        title = (
            f'S{rank}: удары {impacts[w.i].impact_id}…{impacts[w.j].impact_id}; '
            f'{w.n_impacts} удара; T={w.T_mean:.3f} с; '
            f'фаза {w.phase_mean:.1f}° ± {w.phase_max_dev:.1f}°'
        )
        s, X, Y = _axis(
            x0=100, y0=y0, x1=1460, y1=y1,
            xmin=x0, xmax=x1, ymin=-20, ymax=40,
            title=title, xlab='t, с (видео)', ylab='Z, мм',
            xticks=np.arange(math.ceil(x0 * 2) / 2, x1 + 0.01, 0.5),
            yticks=np.arange(-20, 41, 20),
            xfmt='{:.1f}', yfmt='{:.0f}',
        )
        out.extend(s)

        # все удары в окне
        for im in impacts:
            if x0 <= im.t_video <= x1:
                in_series = w.i <= im.idx <= w.j
                c = color if in_series else '#888'
                sw = 1.4 if in_series else 0.8
                op = 0.95 if in_series else 0.45
                out.append(
                    f'<line x1="{X(im.t_video):.1f}" y1="{y0}" x2="{X(im.t_video):.1f}" '
                    f'y2="{y1}" stroke="{c}" stroke-width="{sw}" opacity="{op}"/>'
                )
                out.append(
                    f'<text x="{X(im.t_video):.1f}" y="{y0-2}" font-size="9" '
                    f'text-anchor="middle" fill="{c}">{im.impact_id}</text>'
                )

        m = (frames['t'] >= x0) & (frames['t'] <= x1)
        out.append(_polyline(frames['t'][m], frames['z_table'][m], X, Y, COL_TABLE, 1.6))
        out.append(_polyline(frames['t'][m], frames['z_ball'][m], X, Y, COL_BALL, 1.3))
        for k in range(w.i, w.j + 1):
            im = impacts[k]
            out.append(_diamond(X(im.t_video), Y(im.z_table), 4.5, color))

    out.append('</svg>')
    _save(path, out)


def plot_diagnostics(
    path: str,
    impacts: list[Impact],
    intervals: list[Interval],
    selected: list[Window],
    near: list[Window],
    duration: float,
) -> None:
    W, H = 1500, 780
    out = _head(W, H)
    out.append('<text x="40" y="28" font-size="18" font-weight="bold">movie02_exp: диагностика отбора</text>')
    out.append('<text x="40" y="48" font-size="12">'
               'сверху — фаза ударов; снизу — отношение интервала к локальному периоду; '
               'зелёная полоса — допуск 0.9…1.1 T</text>')
    for rank in range(len(selected)):
        _legend_item(out, 980 + 80 * rank, 42, SERIES_COLORS[rank % len(SERIES_COLORS)],
                     f'S{rank+1}', 'diamond')
    out.append(f'<circle cx="{980 + 80 * len(selected) + 17}" cy="42" r="5" '
               'fill="none" stroke="#ff7f0e" stroke-width="1.4"/>')
    out.append(f'<text x="{980 + 80 * len(selected) + 27}" y="46" font-size="12">near-miss</text>')
    _legend_item(out, 1360, 42, '#777', 'все', 'dot')

    # phase
    s, X, Y = _axis(
        100, 88, 1460, 390, 0, duration, 0, 360,
        'Фаза удара (0° — переход стола снизу вверх через среднее)',
        't, с (видео)', 'фаза, °',
        xticks=_time_ticks(duration), yticks=np.arange(0, 361, 45),
    )
    out.extend(s)
    selected_keys = {w.key for w in selected}
    near_keys = {w.key for w in near}
    color_of: dict[int, str] = {}
    for rank, w in enumerate(selected, 1):
        for k in range(w.i, w.j + 1):
            color_of[k] = SERIES_COLORS[(rank - 1) % len(SERIES_COLORS)]
    for im in impacts:
        if im.idx in color_of:
            out.append(_diamond(X(im.t_video), Y(im.phase_deg), 4.4, color_of[im.idx]))
        else:
            out.append(f'<circle cx="{X(im.t_video):.1f}" cy="{Y(im.phase_deg):.1f}" '
                       f'r="2.2" fill="#777" opacity="0.55"/>')
    for w in near:
        for k in range(w.i, w.j + 1):
            im = impacts[k]
            out.append(f'<circle cx="{X(im.t_video):.1f}" cy="{Y(im.phase_deg):.1f}" '
                       f'r="5" fill="none" stroke="#ff7f0e" stroke-width="1.4"/>')

    # period ratio
    s2, X2, Y2 = _axis(
        100, 470, 1460, 700, 0, duration, 0, 2.6,
        'Отношение интервала к локальному периоду стола',
        't, с (видео; середина интервала)', 'dt / T_local',
        xticks=_time_ticks(duration), yticks=np.arange(0, 2.61, 0.2),
        yfmt='{:.1f}',
    )
    out.extend(s2)
    out.append(f'<rect x="{100}" y="{Y2(1.1):.1f}" width="{1360}" height="{Y2(0.9)-Y2(1.1):.1f}" '
               f'fill="#2ca02c" opacity="0.10"/>')
    out.append(f'<line x1="100" y1="{Y2(1.0):.1f}" x2="1460" y2="{Y2(1.0):.1f}" '
               f'stroke="#2ca02c" stroke-dasharray="4 3" opacity="0.8"/>')

    selected_interval_ids: dict[int, str] = {}
    for rank, w in enumerate(selected, 1):
        for k in range(w.i, w.j):
            selected_interval_ids[k] = SERIES_COLORS[(rank - 1) % len(SERIES_COLORS)]
    near_interval_ids: set[int] = set()
    for w in near:
        for k in range(w.i, w.j):
            near_interval_ids.add(k)

    for iv in intervals:
        if not math.isfinite(iv.ratio):
            continue
        x = X2(impacts[iv.k].t_video + 0.5 * iv.dt)
        y = Y2(iv.ratio)
        if iv.k in selected_interval_ids:
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" '
                       f'fill="{selected_interval_ids[iv.k]}" stroke="#222" stroke-width="0.7"/>')
        else:
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.2" fill="#777" opacity="0.55"/>')
        if iv.k in near_interval_ids:
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="none" '
                       f'stroke="#ff7f0e" stroke-width="1.2"/>')

    out.append('</svg>')
    _save(path, out)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(description='Поиск серий ударов с периодом 1T.')
    ap.add_argument('--measurements', default=DEFAULT_MEASUREMENTS,
                    help='measurements.csv с phase_deg и f_inst_video_hz')
    ap.add_argument('--outdir', default=STAGE, help='каталог этапа для cad/ и fig/')
    ap.add_argument('--min-impacts', type=int, default=4, help='минимум ударов в серии')
    ap.add_argument('--period-tol', type=float, default=0.10, help='допуск dt/T_local')
    ap.add_argument('--phase-tol', type=float, default=20.0, help='допуск фазы, градусы')
    ap.add_argument('--near-phase-max', type=float, default=25.0,
                    help='верхняя граница near-miss по фазе, градусы')
    ap.add_argument('--slow-motion', type=float, default=16.0,
                    help='замедление видео (480 fps → 30 fps = 16)')
    ap.add_argument('--duration', type=float, default=None,
                    help='длительность видео для графика; по умолчанию по кадрам')
    ap.add_argument('--no-figures', action='store_true', help='не строить SVG')
    args = ap.parse_args()

    if args.min_impacts < 2:
        raise SystemExit('--min-impacts должен быть ≥2')
    if args.phase_tol <= 0 or args.period_tol <= 0:
        raise SystemExit('допуски должны быть положительными')
    if args.near_phase_max < args.phase_tol:
        raise SystemExit('--near-phase-max должен быть ≥ --phase-tol')

    source_path = os.path.abspath(args.measurements)
    with open(source_path, 'rb') as fh:
        source_sha = hashlib.sha256(fh.read()).hexdigest()

    frames, impacts, fps, duration = read_input(source_path)
    if args.duration is not None:
        duration = float(args.duration)
    if len(impacts) < args.min_impacts:
        raise SystemExit(f'ударов {len(impacts)} < min_impacts {args.min_impacts}')

    intervals = build_intervals(impacts)
    runs, valid_links = period_runs(intervals, args.period_tol)

    windows: list[Window] = []
    for a, b in runs:
        if b - a + 1 < args.min_impacts:
            continue
        for i in range(a, b - args.min_impacts + 2):
            for j in range(i + args.min_impacts - 1, b + 1):
                windows.append(make_window(impacts, intervals, i, j))

    max_valid = maximal_subset(
        windows, lambda w: w.phase_max_dev <= args.phase_tol + EPS
    )
    selected = select_non_overlapping(max_valid)
    near = maximal_subset(
        windows,
        lambda w: args.phase_tol + EPS < w.phase_max_dev <= args.near_phase_max + EPS,
    )

    params = {
        'min_impacts': args.min_impacts,
        'period_tol': args.period_tol,
        'phase_tol': args.phase_tol,
        'near_phase_max': args.near_phase_max,
        'slow_motion': args.slow_motion,
    }
    checks = build_checks(impacts, intervals, selected, max_valid, near, params)
    failed = [c for c in checks if c['status'] != 'OK']
    if failed:
        raise SystemExit('проверки не пройдены: ' + '; '.join(c['name'] for c in failed))

    write_outputs(
        outdir=os.path.abspath(args.outdir),
        source_path=source_path,
        source_sha=source_sha,
        params=params,
        impacts=impacts,
        intervals=intervals,
        windows=windows,
        max_valid=max_valid,
        selected=selected,
        near=near,
        runs=runs,
        valid_links=valid_links,
        checks=checks,
        duration=duration,
        fps=fps,
    )

    if not args.no_figures:
        fig = os.path.join(os.path.abspath(args.outdir), 'fig')
        plot_coordinates(
            os.path.join(fig, 'coordinates_selected.svg'),
            frames, impacts, selected, duration, fps, args.slow_motion,
        )
        plot_zoom(
            os.path.join(fig, 'series_zoom.svg'),
            frames, impacts, selected, args.slow_motion,
        )
        plot_diagnostics(
            os.path.join(fig, 'selection_diagnostics.svg'),
            impacts, intervals, selected, near, duration,
        )

    print(f'ударов: {len(impacts)}; интервалов: {len(intervals)}')
    print(f'1T-интервалов: {sum(valid_links)}; цепочек: {len(runs)}')
    print(f'окон-кандидатов: {len(windows)}; maximal: {len(max_valid)}; выбрано: {len(selected)}')
    for rank, w in enumerate(selected, 1):
        print(
            f'S{rank}: удары {impacts[w.i].impact_id}…{impacts[w.j].impact_id} '
            f'({w.n_impacts} шт), t={w.t_start:.3f}…{w.t_end:.3f} с, '
            f'T={w.T_mean:.4f} с, фаза {w.phase_mean:.1f}° ± {w.phase_max_dev:.1f}°, '
            f'dt/T={w.period_ratio_min:.3f}…{w.period_ratio_max:.3f}'
        )
    if near:
        print('near-miss:')
        for w in sorted(near, key=rank_key):
            print(
                f'  удары {impacts[w.i].impact_id}…{impacts[w.j].impact_id} '
                f'({w.n_impacts} шт), фаза ±{w.phase_max_dev:.1f}°'
            )


if __name__ == '__main__':
    main()
