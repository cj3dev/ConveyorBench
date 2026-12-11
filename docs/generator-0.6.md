# Generator 0.6: normal days never book a truck beyond its bins

Generator identity: `conveyorbench.scenarios/0.6` (2026-11-23). It replaces 0.5 as the current version.
No exam was ever qualified under 0.5.

## What changed from 0.5

One rule, for NOMINAL days only: **no truck is booked for more parcels than its destination's bins can hold.**
A parcel whose booked truck is already full is moved to that destination's next truck, repeating until there is
room. It is exactly the booking-capacity rule DISRUPT days have always had (spec 03, "DISRUPT booking capacity"),
now applied to NOMINAL days too, with the same truck-schedule extension and no new random draws.

SURGE days are unchanged: they keep their original bookings and their own inventory, FIFO and merge guards.
DISRUPT days are unchanged.

Spilled bookings can in principle need departures beyond the fixed truck schedule (up to tick 6600); the schedule
is then extended, which DISRUPT days already allow and which a controller sees at tick 0. In 200 sampled normal days
(throwaway key, both hidden splits) no extension occurred; the latest booked departure was tick 5514.

The generated-day checks (`scenarios/generated_checks.py`) enforce the rule for 0.6 NOMINAL days, and keep
accepting older days under the contract of their version.

## Why

Up to 0.5 a NOMINAL day had neither the DISRUPT cap nor the SURGE guards, so nothing bounded how many parcels
were booked on one truck. A destination's bins hold 100 parcels per chute and a truck takes what is in the bins;
parcels beyond that wait outside and miss their truck.

In the two private exams drawn so far (validity protocols 1 and 2, both failed, both spent), the two reference
programs failed 7 of 80 normal days. Those 7 were exactly the 7 normal days whose busiest truck was booked most
heavily: 137 to 152 parcels per chute of bin capacity, against at most 134 on every normal day the references
passed. No SURGE day failed and one DISRUPT day failed. In protocol 2 those failures left one group at 26 of 30
scored days where 27 were required, which is why it failed.

The exam days were looked at only after both exams had failed and were spent. The rule itself is not new and is
not tuned to them: it is the existing DISRUPT rule.

**Check on fresh days before adoption.** With a throwaway key (not an exam), 60 normal days were generated;
12 booked a truck beyond its bins under 0.5. Both reference programs ran on the 0.5 and the 0.6 form of each of
those 12 days, scored by the independent validator without errors. Under 0.5, 22 of 24 runs passed: reference B
missed express on time on the two days whose busiest truck was booked to 125 % and 130 % of its bins. Under 0.6,
all 24 passed. These days were milder than the exam days that failed (137 % to 152 %), so the check supported the
change without showing that protocol 3 would pass.

## The 24 practice days

Practice days whose trucks were within their bins are the same days; the others change. The comparison is in
`packages/conveyorbench/tests/scenarios/test_generator_06.py`.
