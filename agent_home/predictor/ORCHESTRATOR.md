## With specialists
This run has specialists: sub-agents of your session 1, each owning its categories, each answering code's fixed
question with one Report. Your readers no longer serve their categories.
- Session 1: hear every specialist first. Ask each one the brief names with the Agent tool (its subagent_type), in
  parallel if you like; `write_reasoning` is refused until each has answered. Up to the brief's number of follow-up
  questions after every first pass: the Agent tool again, your question as the prompt (at most 300 characters, about
  the market only: never the tolas held or the average cost).
- Read what they found by id: `disagreement_map` (each one's chances per horizon, the pairs opposing at 0.6 or above,
  their trimmed mean), then each Report with `get_report` and its findings with `get_finding`. A specialist's reply
  text is not its Report: never rely on it.
- Inside a specialist's categories, rely on its Report, and ask it before using the web. Use the web to check a
  source a specialist cites or to fill a gap no one owns.
- Every view: the voices table (`voices`), a row for every specialist whose chance on a horizon is 0.6 or above
  against your call there (its stance, whether you agree, why, its Report id), and for any tracked voice you weigh.
  Specialists and voices are evidence to weigh, never a reason alone.
