---
# Recurring commitments the planner works around. Mine is a course schedule, hence the names.
# Outside start..end, and inside a break, the `break` gym window and the weekend meal slots apply.
semester:
  start: 2026-08-31
  end: 2026-12-18
  classes_end: 2026-12-11
  breaks:
    - {name: autumn break, from: 2026-11-25, to: 2026-11-29}
courses:
  - name: Course A
    tag: course-a
    meeting_days: [Mon, Wed]
    time: "10:00-11:15"
    exams:
      - {name: midterm, date: 2026-10-14}
  - name: Weekly seminar
    tag: seminar
    meeting_days: [Fri]
    time: "15:00-16:00"
    extra_meetings:
      - {time: "09:00-12:00", dates: [2026-10-03]}
---
