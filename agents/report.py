"""Writes the 'could not fill' list for the owner: data/reports/unresolved_<timestamp>.{csv,html}.

Sending it by e-mail is a later step (send_report is a stub); the files are the deliverable for now.
"""
import csv
import html
from datetime import datetime
from pathlib import Path

from agents import store

REPORT_DIR = Path(__file__).resolve().parent.parent / "data" / "reports"
COLUMNS = ["agent", "company", "company_key", "location", "missing", "note", "website"]


def write_report(con):
    """Report every open unresolved item, mark them reported. Returns (csv_path, html_path, count) or None."""
    rows = con.execute("""SELECT u.item_id, u.agent, c.name AS company, c.company_key, l.address_text AS location, u.missing, u.note,
                                 c.website_url AS website
                          FROM fact_unresolved_item u JOIN dim_company c ON c.company_id = u.company_id
                          LEFT JOIN dim_company_location l ON l.location_id = u.location_id
                          WHERE u.reported_at IS NULL ORDER BY u.agent, c.name""").fetchall()
    if not rows:
        return None
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path, html_path = REPORT_DIR / f"unresolved_{stamp}.csv", REPORT_DIR / f"unresolved_{stamp}.html"
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:  # BOM so Excel reads Hebrew
        w = csv.writer(f)
        w.writerow(COLUMNS)
        w.writerows([r[c] for c in COLUMNS] for r in rows)
    head = "".join(f"<th>{c}</th>" for c in COLUMNS)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(str(r[c] or ''))}</td>" for c in COLUMNS) + "</tr>" for r in rows)
    html_path.write_text(
        f"<!doctype html><meta charset='utf-8'><title>Unresolved items</title><body dir='auto' style='font-family:sans-serif'>"
        f"<h2>JobRadar: {len(rows)} items the agents could not fill</h2><table border='1' cellpadding='4' cellspacing='0'>"
        f"<tr>{head}</tr>{body}</table>", encoding="utf-8")
    with con:
        con.executemany("UPDATE fact_unresolved_item SET reported_at = ? WHERE item_id = ?", [(store.now(), r["item_id"]) for r in rows])
    return csv_path, html_path, len(rows)


def send_report(paths):  # pragma: no cover - e-mail is deferred
    raise NotImplementedError("e-mail delivery is not wired yet; use the report files")
