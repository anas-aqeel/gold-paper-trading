---
name: challenge-premises
description: After the portfolio is shown and before deciding, try to prove your own view wrong with write_reasoning - 3 to 5 competing scenarios for the TT-bar, each with why it could happen, what we would see, the stored evidence, the case against it and a keep or reject verdict - then a pre-mortem.
---

# Challenge your premises

Your blind view is a first guess. Before you decide, try to prove it wrong, then write what survives with
`write_reasoning`.

1. List 3 to 5 competing explanations of where the TT-bar goes over the view's horizon: at least one up and one
   down, flat if it fits, and the one that would hurt your holdings most.
2. For each one:
   - premise: the possibility, in one sentence;
   - why_it_could_happen: if this happened, why could it happen? Name the driver and its path to the TT-bar;
   - what_we_would_see: what the stored prices and news would show if it were true;
   - evidence: look in the stored data, then cite the ids that bear on it, for or against. Prices and news in the
     brief end with their id; `ask` answers carry report, finding and metric ids. Cite only ids you were shown;
     never invent one. If nothing stored supports it, cite what shows the gap and say so;
   - counter_argument: the strongest case against it, even for the one you like;
   - verdict: keep or reject, with verdict_reason in one sentence. Reject what the evidence does not support.
3. Pre-mortem: assume your decision has lost money by the next run. assume_it_lost_because: the most likely reason.
   would_reverse_if: what a later run would have to see to reverse it.
4. Numbers: use `convert_units` and `convert_currency`; never convert in your head.
5. Keep each text short. If what you kept disagrees with your blind view, your decision follows what you kept.
