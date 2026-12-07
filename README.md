# health-planner

Every evening I used to do the same sum by hand: when I could get to the gym around classes and whatever was on my calendar, what the dining hall had that day that I would actually eat, whether that added up to my protein, and which snacks to pack. Afterwards I typed the meals into Garmin. This does that sum. It writes a plan for each of the next seven days into my Obsidian vault, puts the blocks (gym, meals, snacks, wind-down) into a Google Calendar on my phone, sends the gym session to my watch as a Garmin workout, and logs each planned meal in Garmin's food log once it is over. If I drag a block in the calendar app, the plan follows.

Once a week it also looks at my weight trend and moves the calorie target if I'm gaining faster or slower than I meant to.

<!-- screenshot: one day's plan file (Health/Plans/<date>.md) in reading view, showing the session table and the meals with their kcal and protein -->

## What is generic and what is mine

This grew around my week, so it's worth being clear about which parts you can use as they are.

The parts that don't care whose life it is:

- `gcal.py`: a two-way sync between a plan and a Google Calendar, signed in as a service account so there's no OAuth token to expire. Moving an event on the phone moves the block; deleting it skips it.
- `garmin_push.py`: planned sessions become Garmin Connect workouts (supersets, loads, timed holds, a heart-rate zone for cardio) scheduled on their day, and planned meals become Quick Add entries in the food log.
- `push.py`: one Intervals.icu calendar event per planned session, upserted by an external id.
- `planner.py`: fits a gym window, meals and snacks around busy time, picks meals that land near the day's kcal and macro targets, and picks the loads by double progression from your last logged sets.
- The weekly rule in `health.py`: on Mondays, if the 14-day weight trend is below the band in `rate_kg_month`, kcal goes up 150; above it, down 100. It waits two weeks after `start_date`, needs at least four weigh-ins over ten days, and logs each change in `Goals.md`.

The parts that are examples:

- `dining.py` reads one kind of dining-hall menu site (FoodPro: a day page per location, a label page per item). If yours runs the same software, set `MENU_URL` and `MENU_LOCATION`. Anything else needs a small module of your own with `menu(day, offline=False)`; the docstring in `dining.py` gives the shape. With no menu, meals come from the `fallback` list in `Goals.md`.
- The diet filter (`diet.py`) has three groups built in because I needed them: beef, pork and milk as a drink. `DIET_EXCLUDE` picks which apply, and any other word in it is matched against names, ingredients and allergens.
- `Goals.md`, `Training/Program.md` and `Timetable.md` are shaped around a student's week: classes, a dining hall with opening hours, snacks packed in the morning. The files in `examples/` are made up; put your own numbers in.

## What you need

- Linux with systemd user services, Python 3 with PyYAML (I run it on Python 3.14). `python-dateutil` for repeating calendar events and `cryptography` for the Google Calendar sync.
- An Obsidian vault with daily notes. Dataview shows the week table (`dv/health-plan.js`); Day Planner is optional, and its calendar feeds count as busy time.
- The daily notes need the numbers this reads (calories, protein, weight, sleep, HRV, workouts). I get them from my other repo, [garmin-intervals-obsidian](https://github.com/anishgoyal1108/garmin-intervals-obsidian), which also keeps the activity archive the planner reads last week's sets from.
- For the Garmin side, a Python that has `garminconnect` and is logged in. I point `GARMIN_PYTHON` at the venv of [garmin-intervals-bridge](https://github.com/futureweb/garmin-intervals-bridge) and use its tokens; `garmin_push.py` holds the bridge's locks while it works. Exercise sets, today's blood pressure and today's water come from a garmin-connect MCP server (`GARMIN_MCP`, the same launcher garmin-intervals-obsidian uses). All of this is optional: set `gym.push: []` and `phone.log_food: false` and nothing goes to Garmin.
- Optional: an Intervals.icu API key, a Google Cloud service account, and KDE Connect for the water reminders.

## Install

```sh
git clone https://github.com/anishgoyal1108/health-planner
cd health-planner
mkdir -p ~/.config/health-planner
cp .env.example ~/.config/health-planner/env && chmod 600 ~/.config/health-planner/env
ln -s "$PWD/health.py" ~/.local/bin/health
```

Set `VAULT` and `DAILY_NOTE_PATTERN` in the env file. Then copy `examples/Goals.md` to `<vault>/Health/Goals.md` and `examples/Training/Program.md` to `<vault>/Health/Training/Program.md`, and change them. If you have a fixed weekly timetable, copy `examples/Timetable.md` too. Try a day without pushing anything:

```sh
health plan-day tomorrow --no-push
```

That writes `Health/Plans/<date>.md`. When it looks right, install the timers:

```sh
cp systemd/* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now health-daily.timer health-plan.timer health-water.timer
```

`health-plan` runs at 20:30 and keeps the next seven days planned. On the planning day (`groceries.plan_on`, Wednesday by default) it also plans the rest of next week and writes the grocery list for the packed snacks. `health-daily` runs every half hour: it pulls moves and deletions from the calendar into the plans, logs finished meals to Garmin, fetches the morning and evening blood pressure, and rewrites `Health/_Daily/<date>.md`, a short summary I embed in each daily note with `![[Health/_Daily/2026-11-04]]`. `health-water` pings the phone over KDE Connect when I'm behind on water, never during a class or the gym.

When I go to bed, `health bedtime` runs (I call it from the script that turns my lights off). It moves the wind-down to now, works out tomorrow's wake time from tomorrow's first commitment and how long I'd sleep, updates both plans and the calendar, and prints the time.

Everything configurable is in `.env.example` with its default: the vault and its folders, the time zone, the diet filter, the menu provider, the calendar, the Intervals key and athlete id, the Garmin paths, and `HOST_CHECK`. I keep the same vault on two machines, so `HOST_CHECK` points at garmin-intervals-obsidian's `host.sh` and only the elected machine writes anything.

<!-- screenshot: the phone's Google Calendar day view with one day's blocks (gym session, meals, packed snack, wind-down) -->

## The calendar

1. Make a new Google Calendar just for the plans.
2. In Google Cloud, enable the Calendar API, create a service account and download a JSON key to `~/.config/health-planner/gcal-service-account.json`.
3. Share the calendar with the service account's email, with "Make changes to events".
4. Put the calendar id in `GCAL_CALENDAR_ID`.

If you also add the calendar to Day Planner, give it a name listed in `ICS_SKIP` (default `health`), so the planner never reads its own blocks back as busy time.

## Steering a day

The plan file's frontmatter is the plan. Change a time, swap a pick or a load (mark a load `lb_fixed: true` to keep it), set `status: steered` so the nightly run keeps your meals and session, then `health apply <date>` to check it against the menu and push it. `health plan-day <date> --reset` throws the edits away. `health plan-context <date>` prints the day, its menu and its free time as JSON if you'd rather steer it from a script.

## Things to know

- Quote times in the YAML (`"07:00"`). YAML 1.1 reads a bare 07:00 as a number of minutes.
- If Intervals.icu also sends planned workouts to Garmin for you, turn that off or leave `garmin` out of `gym.push`, or the watch gets every session twice.
- Garmin rate-limits logins. Nothing here signs in with a password on each run: `garmin_push.py` reuses the bridge's saved tokens and the MCP server keeps its own.
- It only rewrites files it generated (`generator: health` in the frontmatter), and only when their bytes change.

## Tests

```sh
python3 -m pytest tests
```

They run in a throwaway vault with a fake calendar and no network. Nothing contacts Google, Garmin or Intervals. Use pytest rather than `unittest`: `tests/conftest.py` is what keeps your real env file out of the run.

MIT licence.
