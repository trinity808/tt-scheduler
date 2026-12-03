"""
When each reminder goes out, and what it says: Dr.'s DDS case reminder schedule
for providers (phase 1). Pure rules, no sheet and no email, so every rule can be
tested with plain dates.

The schedule. Day 0 is the date of the exam, and deadlines are calendar days:

    Day 1   upload behavioral observations and testing materials
    Day 3   materials overdue notice        only if materials aren't uploaded
    Day 5   midpoint check-in on the report
    Day 8   report due in 2 days
    Day 10  report due today
    Day 11  overdue notice, director copied only if the report isn't submitted

Every reminder goes to the provider. Reminders stop once the item is complete:
once materials are uploaded (Day 1 and 3), and once the report is submitted
(everything else). A provider who meets every deadline gets at most four.

After the Day 11 notice. If the report still isn't in, a repeat overdue notice goes
out every N business days (Monday to Friday; N is 2 unless the settings say otherwise),
also copied to the directors, until the case is finished or the settings' limit on
repeats is reached. Unlike the schedule above, repeats are counted from the date the
last overdue notice was logged as sent, not from the exam. So a day when the command
didn't run only delays the next one, and a case with no Day 11 notice in the log never
gets repeats, which keeps a first run from emailing every old open case. Holidays are
not special: they count as business days, as they do for the schedule above.

Weekends. Nothing goes out on a Saturday or Sunday. A reminder that falls on one
is moved, in the direction that keeps it useful:
  - Day 8 and Day 10 warn before a deadline, so they move back to the Friday
    before (Dr.'s own rule for Day 8, applied to Day 10 as well). The message
    names the due date, so it stays right when it arrives early.
  - Day 1, 3, 5 and 11 follow something that has already happened, so they move
    on to the Monday after. Day 11 in particular can't go earlier: on the Friday
    before, nothing is overdue yet.
If two reminders end up on the same day, only the later one goes.

What each case needs to know is passed in, not looked up here:
  report_submitted   True once the case has been moved to Finished.
  materials_uploaded True or False when it is known, None when it isn't. Nothing
                     tracks it yet, so it is None, and then Day 3 is not sent
                     (it is "only if materials aren't uploaded", and nobody
                     can say). The rule is written already, so tracking it
                     later means passing the value in, not changing this file.
  already_sent       the keys of reminders already sent for this case. Working
                     out which reminder is due comes first, and only then is
                     the log looked at, so running again the same day never
                     lets an earlier reminder slip out in the later one's place.

The day is counted in Arizona time, which is MST all year (Arizona has no
daylight saving), so a fixed offset is exact and needs no time zone database.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


ARIZONA = timezone(timedelta(hours=-7), "MST")

DAY_1 = "DAY_1"
DAY_3 = "DAY_3"
DAY_5 = "DAY_5"
DAY_8 = "DAY_8"
DAY_10 = "DAY_10"
DAY_11_OVERDUE = "DAY_11_OVERDUE"
OVERDUE_REPEAT = "OVERDUE_REPEAT"

REPORT_DAYS = 10  # the report is due this many calendar days after the exam

BACK = "back"        # a weekend reminder moves to the Friday before
FORWARD = "forward"  # a weekend reminder moves to the Monday after


@dataclass(frozen=True)
class Reminder:
    key: str
    day: int
    label: str
    shift: str
    cc_director: bool = False


SCHEDULE = (
    Reminder(DAY_1, 1, "Day 1 materials request", FORWARD),
    Reminder(DAY_3, 3, "Day 3 materials overdue notice", FORWARD),
    Reminder(DAY_5, 5, "Day 5 report check-in", FORWARD),
    Reminder(DAY_8, 8, "Day 8 report due soon", BACK),
    Reminder(DAY_10, 10, "Day 10 report due", BACK),
    Reminder(DAY_11_OVERDUE, 11, "Day 11 overdue notice", FORWARD, cc_director=True),
)

# The repeat overdue notice isn't in SCHEDULE: it follows the last notice, not the exam date.
REPEAT_REMINDER = Reminder(OVERDUE_REPEAT, 0, "Repeat overdue notice", FORWARD, cc_director=True)
OVERDUE_KEYS = (DAY_11_OVERDUE, OVERDUE_REPEAT)  # the log rows that make up the overdue series
REPEAT_EVERY_DEFAULT = 2  # business days between overdue notices

BY_KEY = {reminder.key: reminder for reminder in SCHEDULE}
BY_KEY[OVERDUE_REPEAT] = REPEAT_REMINDER

MATERIALS_UNKNOWN = "materials status isn't tracked yet, so it isn't sent"


def arizona_today(now=None):
    """Today's date in Arizona. `now` is for tests."""
    return arizona_now(now).date()


def arizona_now(now=None):
    """The current moment in Arizona, as a datetime. `now` is for tests."""
    return (now or datetime.now(timezone.utc)).astimezone(ARIZONA)


def due_date(exam_date, reminder):
    """The calendar day the schedule names, before any weekend move."""
    return exam_date + timedelta(days=reminder.day)


def report_due_date(exam_date):
    return exam_date + timedelta(days=REPORT_DAYS)


def send_date(exam_date, reminder):
    """The day the reminder goes out: its due day, or the nearest weekday it moves to."""
    due = due_date(exam_date, reminder)
    weekday = due.weekday()  # Monday is 0, Saturday 5, Sunday 6
    if weekday < 5:
        return due
    if reminder.shift == BACK:
        return due - timedelta(days=weekday - 4)
    return due + timedelta(days=7 - weekday)


def business_days_between(start, end):
    """The weekdays after `start`, up to and including `end`. 0 if `end` isn't after `start`."""
    count = 0
    day = start
    while day < end:
        day += timedelta(days=1)
        if day.weekday() < 5:
            count += 1
    return count


@dataclass(frozen=True)
class Decision:
    send: Reminder = None          # what to send today, if anything
    already_sent: Reminder = None  # what would have gone today, but already did
    unsent: tuple = ()             # (Reminder, reason) due today that won't go, worth saying
    problem: str = ""              # something a person must fix before a repeat can be judged


def _still_needed(reminder, report_submitted, materials_uploaded):
    """Rule 1: a reminder stops once the item it is about is complete."""
    if report_submitted:
        return False
    if reminder.key == DAY_1:
        return materials_uploaded is not True
    if reminder.key == DAY_3:
        return materials_uploaded is False
    return True


def _repeat_decision(today, overdue_log, every, limit):
    """
    Whether a repeat overdue notice is due today. `overdue_log` is [(key, date or None)] for
    every overdue notice logged as sent for the case, the date being None when the log's
    Sent On cell is empty or isn't a date. Without a logged notice there is nothing to repeat.
    """
    if not overdue_log or today.weekday() >= 5:
        return Decision()
    dates = [on for _, on in overdue_log]
    if any(on is None for on in dates):
        return Decision(
            problem=(
                "can't tell when its last overdue notice was sent (a Sent On cell for it in the "
                "Reminders Sent tab is empty or isn't a date), so no repeat notice is sent"
            )
        )
    if any(key == OVERDUE_REPEAT and on == today for key, on in overdue_log):
        return Decision(already_sent=REPEAT_REMINDER)    # one went today, so say so
    repeats = sum(1 for key, _ in overdue_log if key == OVERDUE_REPEAT)
    if limit is not None and repeats >= limit:
        return Decision()
    if business_days_between(max(dates), today) >= every:
        return Decision(send=REPEAT_REMINDER)
    return Decision()


def decide_reminders(
    exam_date,
    today,
    report_submitted=False,
    materials_uploaded=None,
    already_sent=(),
    overdue_log=(),
    repeat_every=REPEAT_EVERY_DEFAULT,
    repeat_limit=None,
):
    """What to send for one case today. See the module docstring for the rules."""
    due_today = [r for r in SCHEDULE if send_date(exam_date, r) == today]

    unsent = []
    eligible = []
    for reminder in due_today:
        if reminder.key == DAY_3 and materials_uploaded is None and not report_submitted:
            unsent.append((reminder, MATERIALS_UNKNOWN))
        elif _still_needed(reminder, report_submitted, materials_uploaded):
            eligible.append(reminder)

    if not eligible:
        if report_submitted:
            return Decision(unsent=tuple(unsent))
        repeat = _repeat_decision(today, overdue_log, repeat_every, repeat_limit)
        return Decision(
            send=repeat.send, already_sent=repeat.already_sent, problem=repeat.problem, unsent=tuple(unsent)
        )

    chosen = max(eligible, key=lambda r: r.day)
    for reminder in eligible:
        if reminder is not chosen:
            unsent.append((reminder, f"{chosen.label} goes out the same day instead"))

    if chosen.key in already_sent:
        return Decision(already_sent=chosen, unsent=tuple(unsent))
    return Decision(send=chosen, unsent=tuple(unsent))


# --- What the email says --------------------------------------------------


def _short_date(day):
    """Thursday, November 12. The email names no year: it is always about the coming days."""
    return f"{day:%A}, {day:%B} {day.day}"


def _days(count):
    return f"{count} day" if count == 1 else f"{count} days"


def _due_phrase(due, send_on):
    """'today', or 'Thursday, November 12, in 9 days', counted from the day it is sent."""
    days_left = (due - send_on).days
    return "today" if days_left == 0 else f"{_short_date(due)}, in {_days(days_left)}"


def _subject_when(due, send_on):
    """'today' or 'in 2 days', for a subject."""
    days_left = (due - send_on).days
    return "today" if days_left == 0 else f"in {_days(days_left)}"


REPLY_LINE = "Reply to this email with any questions."
SIGN_OFF = "Thank you,\nTrinity Tree Psychological Services"


def build_message(reminder, case_id, exam_date, send_on, provider_name=""):
    """
    (subject, body) for a reminder: the wording Dr. approved. The body names the
    case ID and dates only, never the patient. Every countdown ("in 9 days", "1 day
    overdue") is worked out from the real dates, so a reminder moved off a weekend
    never says something untrue.
    """
    due = report_due_date(exam_date)
    exam = _short_date(exam_date)
    greeting = f"Hello {provider_name.strip()}," if provider_name.strip() else "Hello,"
    case = f"DDS case {case_id}"

    if reminder.key == DAY_1:
        subject = f"{case}: materials needed"
        text = (
            f"Please upload the behavioral observations and testing materials for {case} "
            f"(exam {exam}). The report is due {_due_phrase(due, send_on)}."
        )
    elif reminder.key == DAY_3:
        subject = f"{case}: materials overdue"
        text = (
            f"The behavioral observations and testing materials for {case} (exam {exam}) "
            "have not been uploaded yet. Please upload them as soon as you can. "
            f"The report is due {_due_phrase(due, send_on)}."
        )
    elif reminder.key == DAY_5:
        subject = f"{case}: report check-in"
        text = (
            f"A quick check-in on the report for {case} (exam {exam}). "
            f"It is due {_due_phrase(due, send_on)}."
        )
    elif reminder.key in (DAY_8, DAY_10):
        subject = f"{case}: report due {_subject_when(due, send_on)}"
        text = f"The report for {case} (exam {exam}) is due {_due_phrase(due, send_on)}."
    elif reminder.key in OVERDUE_KEYS:
        subject = f"OVERDUE: {case} report"
        text = (
            f"The report for {case} (exam {exam}) was due on {_short_date(due)} and is now "
            f"{_days((send_on - due).days)} overdue. Dr. Shelton and Dr. Nguyen are copied "
            "on this notice. Please submit it as soon as possible."
        )
    else:
        raise ValueError(f"Unknown reminder: {reminder.key}")

    body = f"{greeting}\n\n{text}\n\n{REPLY_LINE}\n\n{SIGN_OFF}"
    return subject, body
