# Page sources

Generators for the two HTML pages in `docs/`. Icons are Lucide (ISC licence), inlined at build time.

```
python3 -I make_arch_page.py icons ../architecture-map.html arch-template.html
python3 -I make_pipeline_page.py icons ../pipeline-walkthrough.html pipeline-template.html
```

`pipeline_steps.py` holds the walkthrough's 45 steps (Day 1: 29, Day 3: 16). Each artifact is tagged real, computed or simulated.
