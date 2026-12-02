---
name: decide-trade
description: Decide when and how much gold to buy - BUY n whole tolas now, or wait (HOLD) with a plan - from the run's call and the cost of waiting, then write the one decision with write_decision exactly as the final view proposes, with a plain-English reason.
---

# Decide the buy

1. BUY n pays n x (TT-bar sell + Rs 2,000 packing). Those costs are paid whenever we buy: never a reason to wait.
2. Run `remaining_move_after_costs` for the tolas you buy (1 to wait) and the horizon of your next realistic entry,
   with scenarios from your view for it: the TT-bar buy at its end and its chance; its chances_by_flat_band must
   equal that horizon's chances. Its waiting_cost (code stamps it on the view) is how much dearer gold is likely then, a tola.
3. Choose:
   - BUY n now when the call makes a higher price at the next realistic entry more likely (a waiting cost above 0),
     sized by the call's confidence and the cash left; keep cash only for an entry the call gives a real chance.
   - WAIT (HOLD, 0 tolas) only when waiting is cheaper by your own odds: a level whose edge (write_view's answer)
     is at least 0.5% of the sell, or a waiting cost below -0.5% of it. With no edge, buy a step now (1 tola) and
     plan the next: code refuses a wait without one, except within 3 days of a buy (steps are paced, never rushed:
     inside those days a buy needs a reached level, a due fallback or waiting that costs more). No buy at a TT-bar
     read marked market_closed: hold, and a run with an open board buys.
   - Every BUY rests on the call's evidence opened this run (why now, why this size); "waiting has no edge" alone
     is never the reason.
   - Plan around the dated events: prefer buying after a major print. Within 24 hours before a calendar event in
     the playbook (not one dated from the news) a wait needs no edge and no fallback is owed; a BUY then needs
     why_before: why waiting those hours costs more, on evidence opened this run.
   - Never SELL under this goal.
4. proposed.asymmetry: one line weighing buying now against the waiting cost, in rupees a tola.
5. In session 2, after the final view: `write_decision` with its proposed action and tolas. reason: one to three
   short plain sentences a non-trader understands: what we do and why; the main risk is in biggest_risk, so leave it
   out. Do not type a fill price, id or time: code fills them.
