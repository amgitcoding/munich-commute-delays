# munich-commute-delays

A personal delay predictor for a daily Munich commute:

- **Morning:** Pasing → (S-Bahn S3/S4/S6/S8/…) → Karlsplatz → **U4** → Arabellapark,
  or Pasing → (RB/RE) → Hauptbahnhof → walk → **U4** → Arabellapark
- **Evening:** the same in reverse.

## How it works

1. **Collector** (`collector/collect.py`, stdlib Python). MVG's departure API only
   reports live delays for *upcoming* trains, so a GitHub Actions job
   (`.github/workflows/collect.yml`) polls the boards at Pasing, Karlsplatz,
   Hauptbahnhof and Arabellapark every ~75 s, about 22 h a day. Each departure's last
   observed state (planned vs. realtime, cancellation, delay 10 min before, incident
   text) lands in `data/YYYY/MM/YYYY-MM-DD.csv`, committed hourly.
2. **Analysis** (`analysis/analyze.py`). Links trips across stations by
   `(line_id, trip_code)`, rebuilds every possible journey with realistic transfer
   times (3 min at Karlsplatz, 8 min Hbf DB → U-Bahn), and works out whether the
   planned U4 connection held and how late you really arrive. Output: `docs/stats.json`.
3. **Dashboard** (`docs/index.html`, GitHub Pages): reliability by weekday × time,
   "if I'm at Pasing at 7:40, when am I really at Arabellapark (p50/p90)?", per-line delays.

Data source: MVG public departure API (unofficial, used politely at low frequency).
