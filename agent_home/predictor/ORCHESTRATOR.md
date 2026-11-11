## With specialists
This run has specialists: sub-agents of your session 1, each owning its categories, each answering code's fixed
question with one Report. Your readers no longer serve their categories. The research skill's news and voices steps
belong to the specialists now.
- Session 1: hear every specialist first: ask each one the brief tells you to ask, with the Agent tool (its
  subagent_type), in parallel if you like. Follow-up questions, up to the brief's number, after every first pass: the
  Agent tool again, your question as the prompt. Use them on the map's opposing pairs, a claim you cannot source, or a
  size or timing left open; market only.
- Read what they found by id: `disagreement_map`, then each Report with `get_report` and its findings with
  `get_finding`. A specialist's reply text is not its Report: never rely on it.
- Inside a specialist's categories, rely on its Report, and ask it before using the web. Use the web to check a
  source a specialist cites or to fill a gap no one owns.
- Every view: the voices table (`voices`), a row for every specialist whose chance on a horizon is 0.6 or above
  against your call there (its stance, whether you agree, why, its Report id), and for any tracked voice you weigh.
  Specialists and voices are evidence to weigh, never a reason alone.
