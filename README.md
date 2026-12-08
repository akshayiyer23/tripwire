# tripwire

tripwire tells your reps which accounts to call this morning, and why, using real buying signals.

_Work in progress. The full README lands in Stage 10._

## How well does it work?

**Backtest (the headline).** In a point-in-time backtest over the past year, firms tripwire ranked
in its top 25 were about 2x as likely as a random 25 to file a new deal, fund or leadership change
with the SEC in the next 90 days (44-48% vs 21-22%). With 25 firms per test, the true lift could be
anywhere from 1.2x to 3.2x.

**Hand labels (not yet conclusive).** A person graded 30 accounts (great / okay / poor, and would
they contact it). Those first 30 came mostly from the model's own top 20, and 25 of the 30 were
accepted, so precision@5 and precision@25 can't separate tripwire from a hiring-only ranking yet:
both score 100% on the labeled firms. A second measure uses every label: for each two firms graded
differently, is the better one ranked first? On the 10 held-out firms tripwire got 66% of those
pairs right and a hiring-only ranking 48% (a coin flip), but with 10 firms the intervals overlap
(47-80% vs 31-66%). More labels from lower ranks are being added to settle it.
