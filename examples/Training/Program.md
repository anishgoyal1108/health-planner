---
# Example program. Before split_from the `intro` rotation is used, then `split`; every
# deload_every-th week has fewer sets and 85 % of the load.
split_from: 2026-01-12
deload_every: 6
sets: 3
reps: [8, 12]
# lb added once every set reached the top of the rep range
increments: {dumbbell: 5, barbell: 5, machine: 5}
rest_s: {superset: 30, round: 75}
session_note: 5 min warm-up, then a light first set; supersets A1 → A2, 3 rounds
rotation:
  intro: {Mon: full_a, Tue: walk, Wed: full_b, Thu: walk, Fri: full_a, Sat: zone2, Sun: walk}
  split: {Mon: upper_a, Tue: lower_a, Wed: walk, Thu: upper_b, Fri: lower_a, Sat: zone2, Sun: walk}
# garmin: [CATEGORY, NAME] from Garmin's exercise list (optional; without it the watch shows a plain step)
exercises:
  db_bench: {name: Dumbbell Bench Press, kind: dumbbell, garmin: [BENCH_PRESS, DUMBBELL_BENCH_PRESS]}
  db_row: {name: Dumbbell Row, kind: dumbbell, garmin: [ROW, DUMBBELL_ROW]}
  goblet_squat: {name: Goblet Squat, kind: dumbbell, garmin: [SQUAT, GOBLET_SQUAT]}
  push_up: {name: Push-up, kind: bodyweight, reps: [8, 15], garmin: [PUSH_UP, PUSH_UP]}
  plank: {name: Plank, kind: hold, hold_s: 40, garmin: [PLANK, PLANK]}
sessions:
  full_a: {name: Full body A, focus: squat and press, blocks: [[goblet_squat, db_bench], [db_row, plank]]}
  full_b: {name: Full body B, focus: pull and push-ups, blocks: [[db_row, push_up], [goblet_squat, plank]]}
  upper_a: {name: Upper A, blocks: [[db_bench, db_row], [push_up, plank]]}
  upper_b: {name: Upper B, blocks: [[db_row, db_bench], [push_up]]}
  lower_a: {name: Lower A, blocks: [[goblet_squat, plank]], mobility: 10}
  zone2: {name: Zone 2, cardio: {minutes: 40, zone: 2, how: bike or incline walk}, mobility: 10}
  walk: {name: Walk, rest: true, minutes: 30}
---
# Training program

The planner reads the frontmatter. Each plan file shows the day's session with loads from your last logged sets.
