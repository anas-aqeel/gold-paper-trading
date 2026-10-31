"""Collectors (ARCHITECTURE D1: collect() → [Observation | NewsItem]). Owner: builder 'data'.

Each collector checks that its feed and source are active (contracts/registry/feeds.json, sources.json) and allowed by
robots.txt, fetches through goldpaper.data.http, and returns a CollectResult for the single writer. Failures are logged,
never guessed (PHASE1 Price collectors, News collector).
"""
