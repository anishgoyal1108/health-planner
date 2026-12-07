// dv.view("<DV_DIR>/health-plan", { date: "2026-11-04", plans: "Health/Plans" })            one day, planned vs logged
// dv.view("<DV_DIR>/health-plan", { mode: "week", week: 0, plans: "Health/Plans" })         Mon–Sun, one row per day
// Plans are <plans>/<date>.md (health.py plan-day / apply); the planner puts the one-day view into each plan and
// into the daily health note when DV_DIR is set. "Logged" is the daily note's calories and protein and "Gym" its
// `actual` exercise entries (garmin-intervals-obsidian writes both). The daily note is found by its file name, the
// ISO date, unless `daily` gives a Luxon format of its path, e.g. "'Daily'/yyyy/MMMM/yyyy-MM-dd".
// To change a plan, edit its frontmatter (and set `status: steered`), or run `health plan-day <date> --reset`.
const { DateTime } = dv.luxon;
const today = DateTime.now().startOf("day");
const plansDir = String(input?.plans ?? "Health/Plans").replace(/\/+$/, "");
const groceriesDir = String(input?.groceries ?? plansDir.replace(/[^/]*$/, "Groceries")).replace(/\/+$/, "");
const plan = iso => dv.page(`${plansDir}/${iso}`);
const daily = d => dv.page(input?.daily ? d.toFormat(input.daily) : d.toISODate());
const arr = x => (x == null ? [] : Array.from(x));
const sum = (meals, k) => arr(meals).reduce((a, m) => a + arr(m?.picks).reduce((b, p) => b + Number(p?.[k] ?? 0), 0), 0);
const minutes = t => { const [h, m] = String(t).split(":").map(Number); return h * 60 + m; };

const table = box => {
  const tbl = box.createEl("table");
  const head = tbl.createEl("tr");
  for (const h of ["Day", "Session", "Meals (planned)", "Logged", "Gym"]) head.createEl("th", { text: h });
  return tbl;
};

const row = (tbl, d) => {
  const iso = d.toISODate(), p = plan(iso), note = daily(d);
  const tr = tbl.createEl("tr");
  dv.el("span", p ? dv.fileLink(`${plansDir}/${iso}`, false, d.toFormat("ccc d")) : d.toFormat("ccc d"), { container: tr.createEl("td") });
  const w = p?.workout;
  tr.createEl("td", { text: w ? `${w.start ?? "–"} ${w.name ?? ""}${w.light ? " (light)" : ""}${w.deload ? " · deload" : ""}` : "–" });
  tr.createEl("td", { text: p ? `${arr(p.meals).length} · ${Math.round(sum(p.meals, "kcal"))} kcal · ${Math.round(sum(p.meals, "p"))} g P` : "–" });
  tr.createEl("td", { text: note?.calories != null ? `${Math.round(note.calories)} kcal · ${Math.round(note.protein ?? 0)} g P` : (d <= today ? "not logged" : "") });
  const gymMin = arr(note?.actual).filter(e => String(e?.tag ?? "").startsWith("exercise"))
    .reduce((m, e) => m + Math.max(0, minutes(e.end) - minutes(e.start)), 0);
  tr.createEl("td", { text: gymMin >= 20 ? "✓" : d < today ? "✗" : "" });
  return !!p;
};

if (input?.mode === "week") {
  const mon = today.startOf("week").plus({ weeks: Number(input?.week ?? 0) });
  const box = dv.container.createEl("div", { cls: "health-week" });
  const tbl = table(box);
  let any = false;
  for (let i = 0; i < 7; i++) any = row(tbl, mon.plus({ days: i })) || any;
  if (!any) box.createEl("div", { cls: "dv-empty", text: `no plans for this week yet: health plan-week ${input?.week ? "next" : "this"}` });
  const lists = dv.pages(`"${groceriesDir}"`).where(l => arr(l.days).some(x => String(x).slice(0, 10) >= mon.toISODate() && String(x).slice(0, 10) <= mon.plus({ days: 6 }).toISODate())).array();
  for (const l of lists) dv.el("div", dv.fileLink(l.file.path, false, `🛒 groceries (shop ${String(l.shop).slice(0, 10)})`), { container: box });
} else {
  const d = DateTime.fromISO(String(input?.date ?? today.toISODate()));
  const box = dv.container.createEl("div", { cls: "health-plan" });
  if (!row(table(box), d)) box.createEl("div", { cls: "dv-empty", text: `no plan for this day yet: health plan-day ${d.toISODate()}` });
}
