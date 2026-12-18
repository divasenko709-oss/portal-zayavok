import sqlite3
import os
import webbrowser
import threading
from datetime import datetime, timedelta
from flask import Flask, render_template, request, redirect, url_for, flash, send_file, jsonify
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
import io
import openpyxl
import requests
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
app.secret_key = "practice-secret-key"
DB_PATH = os.path.join(os.path.dirname(__file__), "db.sqlite")

UPLOAD_FOLDER = os.path.join('static', 'uploads')
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

DADATA_TOKEN = os.getenv("DADATA_TOKEN")

login_manager = LoginManager()
login_manager.login_view = "login"
login_manager.init_app(app)

class User(UserMixin):
    def __init__(self, id, username, password_hash, role):
        self.id = id
        self.username = username
        self.password_hash = password_hash
        self.role = role

@login_manager.user_loader
def load_user(user_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    conn.close()
    if row:
        return User(row["id"], row["username"], row["password_hash"], row["role"])
    return None

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS zayavka (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            settlement TEXT,
            street TEXT NOT NULL,
            house TEXT NOT NULL,
            problem_type TEXT NOT NULL,
            description TEXT,
            photo TEXT,
            status TEXT DEFAULT 'новая',
            created_at TEXT NOT NULL,
            is_deleted INTEGER DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL
        )
    """)
    try:
        conn.execute("ALTER TABLE zayavka ADD COLUMN settlement TEXT DEFAULT 'ст. Ленинградская'")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE zayavka ADD COLUMN is_deleted INTEGER DEFAULT 0")
    except sqlite3.OperationalError:
        pass

    if not conn.execute("SELECT * FROM users WHERE username = 'administrator'").fetchone():
        conn.execute("INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                     ("administrator", generate_password_hash("12345"), "диспетчер"))
    if not conn.execute("SELECT * FROM users WHERE username = 'заявка'").fetchone():
        conn.execute("INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                     ("заявка", generate_password_hash("12345"), "житель"))

    conn.commit()
    conn.close()

@app.route("/", methods=["GET", "POST"])
@login_required
def index():
    if request.method == "POST":
        settlement = request.form.get("settlement", "ст. Ленинградская").strip()
        street = request.form.get("street", "").strip()
        house = request.form.get("house", "").strip()
        problem_type = request.form.get("problem_type", "").strip()
        description = request.form.get("description", "").strip()

        file = request.files.get('photo')
        filename = None
        if file and file.filename != '':
            filename = secure_filename(file.filename)
            unique_filename = f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{filename}"
            file.save(os.path.join(app.config['UPLOAD_FOLDER'], unique_filename))
            filename = unique_filename

        if not street or not house or not problem_type:
            flash("Заполните улицу, дом и тип проблемы", "error")
            return redirect(url_for("index"))

        conn = get_db()
        cur = conn.execute(
            "INSERT INTO zayavka (settlement, street, house, problem_type, description, photo, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (settlement, street, house, problem_type, description, filename, datetime.now().isoformat(timespec="seconds"))
        )
        conn.commit()
        zayavka_id = cur.lastrowid
        conn.close()

        return redirect(url_for("success", zayavka_id=zayavka_id))

    return render_template("index.html")

@app.route("/success/<int:zayavka_id>")
@login_required
def success(zayavka_id):
    return render_template("success.html", zayavka_id=zayavka_id)

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()

        if not username or not password:
            flash("Введите логин и пароль", "error")
            return redirect(url_for("login"))

        conn = get_db()
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        conn.close()

        if row and check_password_hash(row["password_hash"], password):
            user = User(row["id"], row["username"], row["password_hash"], row["role"])
            login_user(user)
            if user.role == "диспетчер":
                return redirect(url_for("admin"))
            return redirect(url_for("index"))

        flash("Неверный логин или пароль", "error")
        return redirect(url_for("login"))

    return render_template("login.html")

@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))

@app.route("/admin")
@login_required
def admin():
    if current_user.role != "диспетчер":
        flash("Доступ только для диспетчера", "error")
        return redirect(url_for("index"))

    status_filter = request.args.get("status", "все")
    time_filter = request.args.get("time", "all")
    conn = get_db()

    stats = {
        "total": conn.execute("SELECT COUNT(*) FROM zayavka WHERE is_deleted = 0").fetchone()[0],
        "new": conn.execute("SELECT COUNT(*) FROM zayavka WHERE status = 'новая' AND is_deleted = 0").fetchone()[0],
        "in_work": conn.execute("SELECT COUNT(*) FROM zayavka WHERE status = 'в работе' AND is_deleted = 0").fetchone()[0],
        "closed": conn.execute("SELECT COUNT(*) FROM zayavka WHERE status = 'закрыта' AND is_deleted = 0").fetchone()[0],
    }

    top_streets = conn.execute("""
        SELECT settlement, street, COUNT(*) as cnt FROM zayavka
        WHERE is_deleted = 0
        GROUP BY settlement, street ORDER BY cnt DESC LIMIT 5
    """).fetchall()

    query = "SELECT * FROM zayavka WHERE is_deleted = 0"
    params = []

    if status_filter != "все":
        query += " AND status = ?"
        params.append(status_filter)

    if time_filter == "today":
        query += " AND date(created_at) = date('now')"
    elif time_filter == "week":
        query += " AND created_at >= date('now', '-7 days')"

    query += " ORDER BY created_at DESC"
    rows = conn.execute(query, params).fetchall()

    now = datetime.now()
    hour_ago = now - timedelta(minutes=60)
    all_recent = conn.execute("SELECT street, COUNT(*) as cnt FROM zayavka WHERE created_at >= ? AND is_deleted = 0 GROUP BY street", (hour_ago.isoformat(timespec="seconds"),)).fetchall()
    group_streets = {r["street"] for r in all_recent if r["cnt"] >= 3}

    conn.close()

    zayavki = []
    for r in rows:
        item = dict(r)
        item["is_group"] = item["street"] in group_streets
        zayavki.append(item)

    return render_template("admin.html", zayavki=zayavki, status_filter=status_filter, time_filter=time_filter, stats=stats, top_streets=top_streets)

@app.route("/admin/trash")
@login_required
def trash():
    if current_user.role != "диспетчер":
        return redirect(url_for("index"))
    conn = get_db()
    six_months_ago = (datetime.now() - timedelta(days=180)).isoformat(timespec="seconds")
    rows = conn.execute("SELECT * FROM zayavka WHERE is_deleted = 1 AND created_at >= ? ORDER BY created_at DESC", (six_months_ago,)).fetchall()
    conn.close()
    return render_template("trash.html", zayavki=rows)

@app.route("/admin/delete/<int:zayavka_id>")
@login_required
def delete_zayavka(zayavka_id):
    if current_user.role != "диспетчер":
        return redirect(url_for("index"))
    conn = get_db()
    conn.execute("UPDATE zayavka SET is_deleted = 1 WHERE id = ?", (zayavka_id,))
    conn.commit()
    conn.close()
    return redirect(url_for("admin"))

@app.route("/admin/restore/<int:zayavka_id>")
@login_required
def restore_zayavka(zayavka_id):
    if current_user.role != "диспетчер":
        return redirect(url_for("index"))
    conn = get_db()
    conn.execute("UPDATE zayavka SET is_deleted = 0 WHERE id = ?", (zayavka_id,))
    conn.commit()
    conn.close()
    return redirect(url_for("trash"))

@app.route("/admin/hard_delete/<int:zayavka_id>")
@login_required
def hard_delete_zayavka(zayavka_id):
    if current_user.role != "диспетчер":
        return redirect(url_for("index"))
    conn = get_db()
    row = conn.execute("SELECT photo FROM zayavka WHERE id = ?", (zayavka_id,)).fetchone()
    if row and row["photo"]:
        photo_path = os.path.join(app.config['UPLOAD_FOLDER'], row["photo"])
        if os.path.exists(photo_path):
            try:
                os.remove(photo_path)
            except Exception as e:
                print(f"Ошибка удаления фото: {e}")
    conn.execute("DELETE FROM zayavka WHERE id = ?", (zayavka_id,))
    conn.commit()
    conn.close()
    return redirect(url_for("trash"))

@app.route("/admin/status/<int:zayavka_id>/<status>")
@login_required
def change_status(zayavka_id, status):
    if current_user.role != "диспетчер":
        return redirect(url_for("index"))
    if status not in ("новая", "в работе", "закрыта"):
        return redirect(url_for("admin"))
    conn = get_db()
    conn.execute("UPDATE zayavka SET status = ? WHERE id = ?", (status, zayavka_id))
    conn.commit()
    conn.close()
    return redirect(url_for("admin"))

@app.route("/admin/api/count")
@login_required
def api_count():
    conn = get_db()
    total = conn.execute("SELECT COUNT(*) FROM zayavka WHERE is_deleted = 0").fetchone()[0]
    conn.close()
    return jsonify({"total": total})

@app.route("/api/geocode")
@login_required
def geocode():
    address = request.args.get("address", "")
    if not address:
        return jsonify({"error": "Пустой адрес"}), 400
    if not DADATA_TOKEN:
        return jsonify({"error": "Токен DaData не настроен"}), 500
    url = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/suggest/address"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Token {DADATA_TOKEN}"
    }
    payload = {"query": address, "count": 1}
    try:
        response = requests.post(url, json=payload, headers=headers, timeout=5)
        response.raise_for_status()
        data = response.json()
        if data.get("suggestions"):
            suggestion = data["suggestions"][0]
            geo = suggestion.get("data", {})
            lat = geo.get("geo_lat")
            lon = geo.get("geo_lon")
            value = suggestion.get("value")
            if lat and lon:
                return jsonify({"lat": lat, "lon": lon, "address": value})
        return jsonify({"error": "Адрес не найден"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/export")
@login_required
def export_excel():
    if current_user.role != "диспетчер":
        return redirect(url_for("index"))
    conn = get_db()
    rows = conn.execute("SELECT * FROM zayavka WHERE is_deleted = 0 ORDER BY created_at DESC").fetchall()
    conn.close()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Заявки"
    headers = ["ID", "Населенный пункт", "Улица", "Дом", "Тип проблемы", "Описание", "Статус", "Дата"]
    ws.append(headers)
    for r in rows:
        ws.append([r["id"], r["settlement"], r["street"], r["house"], r["problem_type"], r["description"], r["status"], r["created_at"]])
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return send_file(output, download_name="zayavki.xlsx", as_attachment=True)

def open_browser():
    webbrowser.open_new("http://127.0.0.1:5000/")

if __name__ == "__main__":
    init_db()
    threading.Timer(1, open_browser).start()
    app.run(debug=True, host="0.0.0.0", port=5000, use_reloader=False)