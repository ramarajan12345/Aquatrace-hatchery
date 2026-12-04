import os
import sqlite3
import uuid
from flask import Flask, render_template, request, redirect, url_for
import qrcode

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "aquatrace.db")
QR_FOLDER = os.path.join(app.static_folder, "qrcodes")
os.makedirs(QR_FOLDER, exist_ok=True)


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS pl_batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_code TEXT UNIQUE NOT NULL,
                hatchery_name TEXT NOT NULL,
                pl_stage TEXT NOT NULL,
                pl_count INTEGER NOT NULL,
                broodstock_origin TEXT NOT NULL,
                pcr_results TEXT NOT NULL,
                pcr_status TEXT NOT NULL DEFAULT 'CLEAR',
                water_params TEXT NOT NULL,
                feeding_history TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        columns = [
            row["name"] for row in conn.execute("PRAGMA table_info(pl_batches)").fetchall()
        ]
        if "pcr_status" not in columns:
            conn.execute(
                "ALTER TABLE pl_batches ADD COLUMN pcr_status TEXT NOT NULL DEFAULT 'CLEAR'"
            )
        conn.commit()


def evaluate_pcr_status(pcr_text):
    lowered = pcr_text.lower()
    alert_keywords = ["positive", "detected", "alert", "infected", "high risk"]
    if any(word in lowered for word in alert_keywords):
        return "ALERT"
    return "CLEAR"


@app.route("/", methods=["GET", "POST"])
def index():
    init_db()
    if request.method == "POST":
        batch_code = f"PL-{uuid.uuid4().hex[:8].upper()}"
        hatchery_name = request.form["hatchery_name"].strip()
        pl_stage = request.form["pl_stage"].strip()
        pl_count = int(request.form["pl_count"])
        broodstock_origin = request.form["broodstock_origin"].strip()
        pcr_results = request.form["pcr_results"].strip()
        pcr_status = evaluate_pcr_status(pcr_results)
        water_params = request.form["water_params"].strip()
        feeding_history = request.form["feeding_history"].strip()

        with get_db() as conn:
            conn.execute("""
                INSERT INTO pl_batches (
                    batch_code, hatchery_name, pl_stage, pl_count,
                    broodstock_origin, pcr_results, pcr_status,
                    water_params, feeding_history
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                batch_code, hatchery_name, pl_stage, pl_count,
                broodstock_origin, pcr_results, pcr_status,
                water_params, feeding_history
            ))
            conn.commit()

        base_url = os.environ.get("RENDER_EXTERNAL_URL")
        if base_url:
            scan_url = f"{base_url.rstrip('/')}/batch/{batch_code}"
        else:
            scan_url = url_for("batch_detail", batch_code=batch_code, _external=True)

        qr_img = qrcode.make(scan_url)
        qr_path = os.path.join(QR_FOLDER, f"{batch_code}.png")
        qr_img.save(qr_path)

        return redirect(url_for("batch_detail", batch_code=batch_code))

    with get_db() as conn:
        batches = conn.execute(
            "SELECT * FROM pl_batches ORDER BY id DESC"
        ).fetchall()

    return render_template("index.html", batches=batches)


@app.route("/batch/<batch_code>")
def batch_detail(batch_code):
    init_db()
    with get_db() as conn:
        batch = conn.execute(
            "SELECT * FROM pl_batches WHERE batch_code = ?", (batch_code,)
        ).fetchone()

    if not batch:
        return "Batch காணப்படவில்லை (Batch not found)", 404

    qr_rel_path = f"qrcodes/{batch_code}.png"
    return render_template("batch_detail.html", batch=batch, qr_rel_path=qr_rel_path)


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=5000, debug=True)