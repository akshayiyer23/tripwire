# tripwire

tripwire tells your reps which accounts to call this morning, and why, using real buying signals.

_Work in progress. The full README lands in Stage 10._

## How well does it work?

**Backtest (the headline).** In a point-in-time backtest over the past year, firms tripwire ranked
in its top 25 were about 2x as likely as a random 25 to file a new deal, fund or leadership change
with the SEC in the next 90 days (44-48% vs 21-22%). With 25 firms per test, the true lift could be
anywhere from 1.2x to 3.2x.

**Hand labels (40 so far).** A person graded 40 accounts (great / okay / poor, and would they
contact it): the first 30 came mostly from the model's own top 20, and 10 more were drawn at random
from ranks 40-150. Precision@5 and precision@25 still can't separate tripwire from a hiring-only
ranking (both 100% on the labeled firms in their top 25), because almost every labeled top-25 firm
was accepted. A second measure uses every label: for each two firms graded differently, is the
better one ranked first? On all 40, tripwire gets 88% of those pairs right (95% interval 84-90%)
and a hiring-only ranking 78% (74-81%). On the 13 held-out firms it is 84% vs 73%, with wider,
overlapping intervals, and one held-out label (a lender) helped shape a rule, which flatters that
number.

**A trade-off we chose.** Commercial mortgage lenders (spotted from their 10-K's lending language)
now score at half, since they lend against property more than they buy it. That pushed Arbor
Realty Trust, a lender a labeler rated "okay, would contact", out of the top 25. We kept the rule:
the other three lenders in the labels were all graded "poor", and a rep can still find Arbor
further down the list.
