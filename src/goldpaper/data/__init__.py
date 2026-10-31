"""Layer 1, DATA (ARCHITECTURE §1): collectors → single writer → store, with data checks and news dedupe.

Owner: builder 'data'. Modules: http, robots, store_schema, db, writer, checks, dedupe, collectors/*.
Nothing here talks to the model; nothing here reads the web except the collectors, and only registry feeds.
"""
