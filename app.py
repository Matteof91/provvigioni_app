import os
import sqlite3
from functools import wraps
from datetime import date
from flask import Flask, render_template, request, redirect, url_for, Response, send_from_directory

# Prova a importare psycopg2 (per Postgres in cloud, opzionale in locale)
try:
    import psycopg2
except ImportError:
    psycopg2 = None

app = Flask(__name__, static_folder="static")

# -------- Config DB (Postgres se DATABASE_URL, altrimenti SQLite) --------
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
IS_POSTGRES = DATABASE_URL.startswith("postgres")
SQLITE_PATH = "provvigioni.db"

def connect():
    if IS_POSTGRES:
        assert psycopg2 is not None, "psycopg2 non installato (serve solo in cloud)."
        return psycopg2.connect(DATABASE_URL)
    return sqlite3.connect(SQLITE_PATH)

def qmarks_to_postgres(sql: str) -> str:
    return sql.replace("?", "%s") if IS_POSTGRES else sql

def execute(query, params=(), fetch=None):
    sql = qmarks_to_postgres(query)
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(sql, params)
        rows = None
        if fetch == "all":
            rows = cur.fetchall()
        elif fetch == "one":
            rows = cur.fetchone()
        conn.commit()
        return rows

# -------- Auth semplice (Basic Auth) --------
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "").strip()

def requires_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not ADMIN_PASSWORD:  # se non impostata, niente login
            return f(*args, **kwargs)
        auth = request.authorization
        if not auth or auth.username != "admin" or auth.password != ADMIN_PASSWORD:
            return Response("Login richiesto", 401, {"WWW-Authenticate": 'Basic realm="Provvigioni"'})
        return f(*args, **kwargs)
    return decorated

# -------- Inizializza DB --------
def init_db():
    if IS_POSTGRES:
        create_sql = """
            CREATE TABLE IF NOT EXISTS clienti (
                id SERIAL PRIMARY KEY,
                nome TEXT NOT NULL,
                mese TEXT NOT NULL,
                tipo TEXT NOT NULL DEFAULT 'Hardware',
                valore REAL NOT NULL DEFAULT 0,
                provvigione REAL NOT NULL DEFAULT 0,
                ricorrente INTEGER NOT NULL DEFAULT 0,
                nota TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_mese ON clienti(mese);
        """
        with connect() as conn:
            cur = conn.cursor()
            cur.execute(create_sql)
            conn.commit()
    else:
        execute("""
            CREATE TABLE IF NOT EXISTS clienti (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nome TEXT NOT NULL,
                mese TEXT NOT NULL,
                tipo TEXT NOT NULL DEFAULT 'Hardware',
                valore REAL NOT NULL DEFAULT 0,
                provvigione REAL NOT NULL DEFAULT 0,
                ricorrente INTEGER NOT NULL DEFAULT 0,
                nota TEXT NOT NULL DEFAULT ''
            )
        """)
        execute("CREATE INDEX IF NOT EXISTS idx_mese ON clienti(mese)")

with app.app_context():
    init_db()

# -------- Mesi & utilità --------
MESI_IT = [
    "Gennaio","Febbraio","Marzo","Aprile","Maggio","Giugno",
    "Luglio","Agosto","Settembre","Ottobre","Novembre","Dicembre"
]
MESE_TO_NUM = {m: i+1 for i, m in enumerate(MESI_IT)}

def split_mese_it(mese_str: str):
    parts = mese_str.strip().split()
    if len(parts) != 2:
        return None, None
    nome, anno = parts[0], parts[1]
    try:
        return nome, int(anno)
    except:
        return nome, None

def month_sort_key(mese_str: str):
    nome, anno = split_mese_it(mese_str)
    if nome in MESE_TO_NUM and isinstance(anno, int):
        return (anno, MESE_TO_NUM[nome])
    return (0, 0)

# Proiezioni rinnovi: quanti anni avanti
PROJECTION_YEARS = 10

def build_per_mese(include_projections: bool, only_projections: bool):
    tutte = execute("SELECT id, nome, tipo, mese, valore, provvigione, ricorrente, nota FROM clienti", fetch="all") or []
    per_mese = {}
    real_keys = set()
    for r in tutte:
        mid, nome, tipo, mese, valore, provv, ric, nota = r
        per_mese.setdefault(mese, []).append(r)
        real_keys.add((mese, nome, tipo))

    if include_projections:
        for r in tutte:
            _id, nome, tipo, mese, valore, provv, ric, nota = r
            if tipo == "Licenza" and ric == 1:
                base_nome, base_anno = split_mese_it(mese)
                if base_nome in MESE_TO_NUM and isinstance(base_anno, int):
                    for k in range(1, PROJECTION_YEARS + 1):
                        mese_future = f"{base_nome} {base_anno + k}"
                        if (mese_future, nome, tipo) in real_keys:
                            continue
                        r_proj = (None, nome, tipo, mese_future, valore, round(valore*0.05,2), 1, "Rinnovo (proiezione)")
                        per_mese.setdefault(mese_future, []).append(r_proj)

    if only_projections:
        for m in list(per_mese.keys()):
            per_mese[m] = [row for row in per_mese[m] if row[0] is None]
            if not per_mese[m]:
                del per_mese[m]
    return per_mese

# -------- Rotte --------
@app.route("/")
@requires_auth
def index():
    filtro = request.args.get("filtro", "all")
    include_projections = (filtro in ("all", "proiezioni"))
    only_projections = (filtro == "proiezioni")

    per_mese = build_per_mese(include_projections, only_projections)
    mesi_ordinati = sorted(per_mese.keys(), key=month_sort_key)

    riepilogo = []
    for mese in mesi_ordinati:
        voci = per_mese[mese]
        totale = sum(v[5] for v in voci)
        riepilogo.append({"nome": mese, "totale": totale, "dettagli": voci})
    return render_template("index.html", mesi=riepilogo, filtro=filtro)

@app.route("/aggiungi", methods=["GET", "POST"])
@requires_auth
def aggiungi():
    if request.method == "POST":
        nome = request.form["nome"].strip()
        tipo = request.form["tipo"]
        ricorrente = 1 if request.form.get("ricorrente") else 0

        mesi_rate = request.form.getlist("mesi_rate[]")
        anni_rate = request.form.getlist("anni_rate[]")
        importi_rate = request.form.getlist("importi_rate[]")

        for mese_nome, anno, valore in zip(mesi_rate, anni_rate, importi_rate):
            if mese_nome.strip() and anno.strip() and valore.strip():
                quota = float(valore)
                mese_full = f"{mese_nome.strip()} {anno.strip()}"
                provv = round(quota * 0.05, 2)
                execute(
                    "INSERT INTO clienti (nome, tipo, mese, valore, provvigione, ricorrente, nota) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (nome, tipo, mese_full, quota, provv, ricorrente, "Rata")
                )
        return redirect(url_for("index"))

    current_year = date.today().year
    years = list(range(current_year, current_year + 11))
    return render_template("aggiungi.html", mesi_it=MESI_IT, years=years)

@app.route("/mese/<mese>")
@requires_auth
def dettagli_mese(mese):
    reali = execute(
        "SELECT id, nome, tipo, valore, provvigione, ricorrente, nota FROM clienti WHERE mese = ?",
        (mese,), fetch="all"
    ) or []
    real_keys = {(mese, r[1], r[2]) for r in reali}

    proiezioni = []
    licenze = execute("SELECT id, nome, tipo, mese, valore, provvigione, ricorrente, nota FROM clienti WHERE tipo='Licenza' AND ricorrente=1", fetch="all") or []
    tgt_nome, tgt_anno = split_mese_it(mese)
    if tgt_nome and isinstance(tgt_anno, int):
        for r in licenze:
            _id, nome, tipo, base_mese, valore, provv, ric, nota = r
            base_nome, base_anno = split_mese_it(base_mese)
            if base_nome == tgt_nome and (mese, nome, tipo) not in real_keys:
                proiezioni.append((None, nome, tipo, mese, valore, round(valore*0.05,2), 1, "Rinnovo (proiezione)"))

    dettagli = list(reali) + proiezioni
    return render_template("mese.html", mese=mese, dettagli=dettagli)

@app.route("/elimina/<int:id>")
@requires_auth
def elimina(id):
    execute("DELETE FROM clienti WHERE id = ?", (id,))
    return redirect(url_for("index"))

@app.route("/modifica/<int:id>", methods=["GET", "POST"])
@requires_auth
def modifica(id):
    cliente = execute(
        "SELECT id, nome, tipo, mese, valore, provvigione, ricorrente, nota FROM clienti WHERE id = ?",
        (id,), fetch="one"
    )
    if not cliente:
        return "Cliente non trovato", 404

    if request.method == "POST":
        nome = request.form["nome"].strip()
        tipo = request.form["tipo"]
        mese = request.form["mese"].strip()
        valore = float(request.form.get("valore", "0") or 0)
        ricorrente = 1 if request.form.get("ricorrente") else 0
        nota = request.form.get("nota","").strip()
        provvigione = round(valore * 0.05, 2)

        execute(
            "UPDATE clienti SET nome=?, tipo=?, mese=?, valore=?, provvigione=?, ricorrente=?, nota=? WHERE id=?",
            (nome, tipo, mese, valore, provvigione, ricorrente, nota, id)
        )
        return redirect(url_for("index"))

    try:
        anno_corrente = int(cliente[3].split(" ")[1])
    except:
        anno_corrente = date.today().year
    years = list(range(min(anno_corrente, date.today().year), date.today().year + 11))
    return render_template("modifica.html", cliente=cliente, mesi_it=MESI_IT, years=years)

# Statistiche (endpoint richiesto dai template)
@app.route("/statistiche")
@requires_auth
def statistiche():
    filtro = request.args.get("filtro", "all")
    include_projections = (filtro in ("all", "proiezioni"))
    only_projections = (filtro == "proiezioni")

    per_mese = build_per_mese(include_projections, only_projections)
    mesi_ordinati = sorted(per_mese.keys(), key=month_sort_key)

    labels = mesi_ordinati
    totals = [round(sum(v[5] for v in per_mese[m]), 2) for m in mesi_ordinati]
    return render_template("statistiche.html", labels=labels, totals=totals, filtro=filtro)

# Service Worker alla root per PWA
@app.route("/service-worker.js")
def service_worker():
    return send_from_directory(app.static_folder, "service-worker.js", mimetype="application/javascript")

if __name__ == "__main__":
    app.run(debug=True)
