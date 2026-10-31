# Test fixtures

Recorded or hand-made inputs. **Tests never use the network**: the `fake_transport` fixture (tests/conftest.py)
serves these files for the URLs in `http_map.json`, and any other URL raises `OSError`.

- `prices/`: exact copies of your tools' sample outputs from 27 Oct 2026 (`src/prices/sample-output-*.json`): real data.
  `live_gold_rate-v3-2026-10-27.json` (v3: TT-bar sell 422,156 / buy 420,956, world spot 4,061.16) and
  `association_rate-v2-2026-10-27.json` (the sarafa.pk card, Rs 418,800). `old-sarafa-v2-…` is the older v2 sample.
- `news/`, `gold_api/`, `robots/`: hand-made, small. Everything marked "(Illustrative)" is invented to show the shape;
  links point to example.org. Real: the association figures of 27 Oct (Rs 422,136, down Rs 1,300, 10 g Rs 361,913,
  $3,996/oz; research 08) and Business Recorder's article number 40446128 for that story.
  `brecorder-latest-news.xml` also carries one item with instructions hidden in the text, for the guardrail and
  sanitiser tests.
