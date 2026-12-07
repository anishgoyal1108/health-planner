---
# Every number here is an example. Quote times ("07:00"): YAML reads a bare 07:00 as a number.
goal: one line on what you are working towards
kcal: 2300
protein: 130
fat: 70
# carbs: what kcal leaves after protein and fat, unless set
start_date: 2026-01-05
# the weekly rule aims the 14-day weight trend into this band (kg per month; negative to lose)
rate_kg_month: [0.25, 0.5]
rest_day_cut_kcal: 250
changelog: []
# weigh-ins from before the daily notes had a weight: [{date: 2026-01-02, kg: 70.0}, ...]
weigh_ins_before_sync: []
water:
  goal_l: 2.5
  remind: {from: "07:00", until: "20:30", by_18: 0.85, every_min: 90}
gym:
  days: [Mon, Tue, Thu, Fri, Sat]
  windows: {weekday: "06:30-07:30", Sat: "09:00-10:00", Sun: "10:00-11:00", break: "10:00-11:00"}
  # where a planned session goes: intervals (a calendar event), garmin (a workout on the watch), or []
  push: [intervals, garmin]
day:
  bp_am: "06:15"
  bp_pm: "21:00"
  weekday_morning:
    - {from: "07:40", to: "08:10", what: "shower, get ready", tag: "#act/wellness"}
    - {from: "08:15", to: "08:55", what: "breakfast", tag: "#act/meal"}
dining:
  meal_minutes: 45
  hours: {weekday: "07:00-21:00", Sat: "10:00-21:00", Sun: "10:00-21:00"}
  periods:
    weekday: {Breakfast: "07:00-11:00", Lunch: "11:00-16:00", Dinner: "16:00-21:00"}
    weekend: {Brunch: "10:00-16:00", Dinner: "16:00-21:00"}
  slots:
    weekday: {lunch: "11:30-14:30", lunch_at: "12:30", snack: "15:00-16:30", snack_at: "15:30",
              dinner: "17:30-20:00", dinner_at: "18:30", late_snack: "20:00-21:00"}
    weekend: {pre_gym: {Sat: "08:30"}, brunch: {Sat: "10:30", Sun: "11:30"}, dinner: "17:30-20:00", dinner_at: "18:30"}
  split: {breakfast: 0.25, brunch: 0.32, lunch: 0.3, dinner: 0.3, snack: 0.15, pre-gym: 0.08}
  protein_per_meal: 35
  snacks:
    - name: Greek yogurt + granola
      kcal: 300
      p: 20
      c: 40
      f: 7
      buy:
        - {item: "Greek yogurt cup (5.3 oz)", qty: 1, cold: true}
        - {item: granola, qty: 0.5, unit: cup, pack: 8, pack_name: "bag of granola", keeps: true}
    - name: peanut butter sandwich
      kcal: 380
      p: 14
      c: 40
      f: 18
      buy:
        - {item: bread, qty: 2, unit: slice, pack: 20, pack_name: "loaf of bread", keeps: true}
        - {item: peanut butter, qty: 2, unit: tbsp, keeps: true}
    - {name: banana, kcal: 105, p: 1, c: 27, f: 0, buy: [{item: banana, qty: 1}]}
    - name: protein shake
      kcal: 160
      p: 30
      c: 6
      f: 3
      buy: [{item: protein shake, qty: 1, pack: 12, pack_name: "case of 12 protein shakes", keeps: true}]
  # when the hall is closed or has no menu
  fallback:
    - {name: rice bowl with chicken, kcal: 750, p: 45, c: 85, f: 22}
  closures: []
sleep:
  target_h: 7.5
  latency_min: 20
  prep_min: 45
  earliest_wake: "05:30"
  latest_wake: "08:00"
  bed_earliest: "21:30"
  bed_latest: "23:30"
  wake_fade: 30
  bed_fade: 20
  max_h: 9
phone:
  # log each planned meal to Garmin's food log once it is over
  log_food: false
  # calendar_id: or GCAL_CALENDAR_ID in the env file
groceries:
  day: Sun
  plan_on: Wed
---
# Goals

The frontmatter above is what the planner reads. The weekly rule adds lines to `changelog` when it changes `kcal`.
