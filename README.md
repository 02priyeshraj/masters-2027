# Master's 2027

Planner for master's degrees starting in 2027: courses, colleges, fees, deadlines and scholarships in computer science and data, startups and entrepreneurship, and physics.

Live site: https://02priyeshraj.github.io/masters-2027/

- `index.html` is the whole site. `colleges.json` and `scholarships.json` hold the details, each with links to official pages.
- `monitor/check.py` runs every Monday (`.github/workflows/check-pages.yml`). It compares every linked official page with the week before and writes `updates.json`, which the site shows under Not confirmed. It never edits the details.
