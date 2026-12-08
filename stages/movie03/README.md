# Универсальный трекинг эксперимента

Этап переводит конвейер измерений [movie02](../movie02/README.md) с одного
видео (`movie01.mp4`) на произвольное похожее видео: вибростол с шариком
Ø10 мм в прозрачной трубке. Ручные константы (ROI, центр `CX`, радиусы,
пороги, fps, масштаб) заменяются автоопределением по самому видео.

Требования:

- Устойчивость к другому ракурсу и геометрии сцены, разрешению, fps,
  освещению, фону и лёгкому движению камеры.
- Шарик отслеживается **по центру**: в нижних точках часть шарика может
  быть закрыта платформой; трек не должен пропадать на ударах, иначе
  смазываются времена ударов.
- Трекер всегда возвращает положение шарика: видимая верхняя дуга →
  центр, режим контакта (центр = дно выемки − радиус), прогноз по
  параболе свободного полёта; кадр помечается источником позиции.
- Время удара считается субкадрово по корню параболы зазора
  (кадры до/после контакта), а не по кадру контакта.

Испытание: первые 15 секунд каждого из двух видео в `measurement/`.

- по 3 кадра на видео с наложенным трекингом (начало / середина /
  конец + кадр удара, если попал в интервал);
- график положения центра шарика и стола от секунды видео (px и мм);
- анализ реалистичности: физика полёта (параболичность, ускорение ≈ g
  с учётом замедления) + визуальная проверка на размеченных кадрах.

# Формат результата

- `cad/` — универсальный конвейер и CSV/JSON результатов;
- `pic/` — растровые изображения (кадры с разметкой, превью графиков);
- `fig/` — векторные графики SVG;
- `Report.md` — отчёт и стоимость генерации, `Interview.md` — вопросы.

# Быстрый прогон нового видео

```bash
cd cad
python3 autocalib.py /path/to/video.mp4 --t1 15 --out calib_x.json
python3 candidates.py /path/to/video.mp4 calib_x.json --tag x
# при необходимости выбрать кандидата по fig/candidates_x.svg:
python3 choose_candidate.py calib_x.json --index 2
python3 track_table.py /path/to/video.mp4 calib_x.json --out table_x.csv
python3 track_ball.py  /path/to/video.mp4 calib_x.json table_x.csv --out ball_x.csv
python3 build_measurements.py calib_x.json --table table_x.csv --ball ball_x.csv \
        --out measurements_x.csv --tag x
python3 analyze.py calib_x.json --measurements measurements_x.csv \
        --impacts impacts_x.csv --summary summary_x.json --out analysis_x.json
python3 figures.py calib_x.json --tag x --measurements measurements_x.csv \
        --impacts impacts_x.csv --ball ball_x.csv
```

`run_all.sh` делает это для двух текущих видео; `SELECT_V1`/`SELECT_V2`
в окружении фиксируют номер кандидата.

# Результаты этапа

- Отчёт: [Report.md](./Report.md)
- Вопросы и решения: [Interview.md](./Interview.md)
- Код: [`cad/autocalib.py`](./cad/autocalib.py) (автокалибровка, период
  стола, коридор шарика, масштаб), [`cad/track_table.py`](./cad/track_table.py),
  [`cad/track_ball.py`](./cad/track_ball.py) (глобальная DP-траектория
  центра), [`cad/build_measurements.py`](./cad/build_measurements.py),
  [`cad/analyze.py`](./cad/analyze.py), [`cad/figures.py`](./cad/figures.py)
- Лист кандидатов и ручной выбор: [`cad/candidates.py`](./cad/candidates.py),
  [`cad/choose_candidate.py`](./cad/choose_candidate.py)
- Воспроизведение: [`cad/run_all.sh`](./cad/run_all.sh)

**V1** (`VID_20261208_105459_403.mp4`, первые 15 с): 449 кадров,
масштаб 1.60 px/мм (r=8), период стола 1.48 с, ход дна 39.6 мм; шарик
подтверждён на всех 449 кадрах (448 видимых + 1 интерполяция), метки
на шарике. Удары = локальные минимумы высоты шарика над столом (полёт
≥2 мм до/после): **14 ударов**, `e` медиана **0.65** (7 валидных).
Замедление **k=16** (задано), `k_traj=13.1`; реальное ускорение полёта
−14.7 м/с² (1.49g — оговорка по масштабу/трубке). Max/p95 скачок
центра 16/4 px.

- График: [`fig/positions_v1.svg`](./fig/positions_v1.svg)
- Диагностика ударов и e: [`fig/impacts_v1.svg`](./fig/impacts_v1.svg),
  [`cad/e_vs_impact_v1.csv`](./cad/e_vs_impact_v1.csv)
- Кадры с трекингом: [`pic/track_v1_start.png`](./pic/track_v1_start.png),
  [`pic/track_v1_mid.png`](./pic/track_v1_mid.png),
  [`pic/track_v1_impact.png`](./pic/track_v1_impact.png)
- Кандидаты: [`fig/candidates_v1.svg`](./fig/candidates_v1.svg)

**V2** (`VID_20261208_110145_592.mp4`, первые 15 с): 431 кадр,
масштаб 4.00 px/мм (r=20), период стола 1.59 с, ход дна 21.5 мм.
Шарика **нет в кадре первые 4.73 с** (136 кадров `absent`, не
размечаются и не пишутся в таблицу); далее 267 видимых + 28
интерполяций. Удары: **5** (полёт ≥2 мм до/после), `e` медиана **0.45**
(2 валидных). Замедление **k=16** (`k_traj=16.2`); реальное ускорение
полёта −9.6 м/с² (≈g). Max/p95 скачок 43/13 px (быстрый удар-подброс).

- График: [`fig/positions_v2.svg`](./fig/positions_v2.svg)
- Диагностика ударов и e: [`fig/impacts_v2.svg`](./fig/impacts_v2.svg),
  [`cad/e_vs_impact_v2.csv`](./cad/e_vs_impact_v2.csv)
- Кадры с трекингом (те же моменты): [`pic/track_v2_start.png`](./pic/track_v2_start.png)
  (шарика нет — без трека), [`pic/track_v2_mid.png`](./pic/track_v2_mid.png),
  [`pic/track_v2_impact.png`](./pic/track_v2_impact.png)
- Кандидаты: [`fig/candidates_v2.svg`](./fig/candidates_v2.svg)

Данные: [`cad/measurements_v1.csv`](./cad/measurements_v1.csv),
[`cad/measurements_v2.csv`](./cad/measurements_v2.csv),
[`cad/impacts_v1.csv`](./cad/impacts_v1.csv),
[`cad/impacts_v2.csv`](./cad/impacts_v2.csv),
[`cad/summary_v1.json`](./cad/summary_v1.json),
[`cad/summary_v2.json`](./cad/summary_v2.json),
[`cad/analysis_v1.json`](./cad/analysis_v1.json),
[`cad/analysis_v2.json`](./cad/analysis_v2.json).

