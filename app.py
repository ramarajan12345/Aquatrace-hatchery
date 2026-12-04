import io
import os
import sqlite3
import uuid
from urllib.parse import urlparse
from flask import Flask, render_template, request, redirect, url_for, send_file
import qrcode

try:
    import psycopg2
    import psycopg2.extras
except ImportError:
    psycopg2 = None

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "aquatrace.db")
QR_FOLDER = os.path.join(app.static_folder, "qrcodes")
os.makedirs(QR_FOLDER, exist_ok=True)


def get_database_url():
    url = os.environ.get("DATABASE_URL", "").strip()
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    return url


def is_postgres():
    return bool(get_database_url())


class DBConnectionWrapper:
    def __init__(self, conn, postgres=False):
        self._conn = conn
        self._postgres = postgres

    def _adapt_sql(self, sql):
        if self._postgres:
            return sql.replace("?", "%s")
        return sql

    def execute(self, sql, params=None):
        adapted = self._adapt_sql(sql)
        if self._postgres:
            cur = self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            cur.execute(adapted, params or ())
            return cur
        return self._conn.execute(adapted, params or ())

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type:
            self.rollback()
        else:
            self.commit()
        self.close()


def get_db():
    db_url = get_database_url()
    if db_url:
        if psycopg2 is None:
            raise RuntimeError("psycopg2-binary is required for PostgreSQL connection.")
        parsed = urlparse(db_url)
        sslmode = "disable" if parsed.hostname in ("localhost", "127.0.0.1") else "require"
        conn = psycopg2.connect(db_url, sslmode=sslmode)
        return DBConnectionWrapper(conn, postgres=True)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return DBConnectionWrapper(conn, postgres=False)


def init_db():
    with get_db() as conn:
        if is_postgres():
            conn.execute("""
                CREATE TABLE IF NOT EXISTS pl_batches (
                    id SERIAL PRIMARY KEY,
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
            conn.execute("""
                ALTER TABLE pl_batches
                ADD COLUMN IF NOT EXISTS pcr_status TEXT NOT NULL DEFAULT 'CLEAR'
            """)
        else:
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


def evaluate_pcr_status(pcr_text):
    lowered = pcr_text.lower()
    alert_keywords = ["positive", "detected", "alert", "infected", "high risk"]
    if any(word in lowered for word in alert_keywords):
        return "ALERT"
    return "CLEAR"


def build_scan_url(batch_code):
    base_url = (
        os.environ.get("RENDER_EXTERNAL_URL")
        or os.environ.get("APP_BASE_URL")
        or ""
    ).strip()
    if base_url:
        return f"{base_url.rstrip('/')}/batch/{batch_code}"
    return url_for("batch_detail", batch_code=batch_code, _external=True)


def generate_qr_bytes(batch_code):
    scan_url = build_scan_url(batch_code)
    qr_img = qrcode.make(scan_url)
    buf = io.BytesIO()
    qr_img.save(buf, format="PNG")
    buf.seek(0)
    return buf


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

        try:
            qr_buf = generate_qr_bytes(batch_code)
            qr_path = os.path.join(QR_FOLDER, f"{batch_code}.png")
            with open(qr_path, "wb") as f:
                f.write(qr_buf.getvalue())
        except Exception:
            pass

        return redirect(url_for("batch_detail", batch_code=batch_code))

    with get_db() as conn:
        batches = conn.execute(
            "SELECT * FROM pl_batches ORDER BY id DESC"
        ).fetchall()

    return render_template("index.html", batches=batches)


@app.route("/qr/<batch_code>.png")
def qr_image(batch_code):
    init_db()
    with get_db() as conn:
        batch = conn.execute(
            "SELECT batch_code FROM pl_batches WHERE batch_code = ?", (batch_code,)
        ).fetchone()

    if not batch:
        return "Batch காணப்படவில்லை (Batch not found)", 404

    qr_buf = generate_qr_bytes(batch_code)
    return send_file(qr_buf, mimetype="image/png")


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
