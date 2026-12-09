"""Каталог фильмов и сериалов на Flask."""

import argparse
import os
import re
import site
import sqlite3
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent
project_packages = ROOT / ".venv" / "Lib" / "site-packages"
if project_packages.is_dir():
    site.addsitedir(str(project_packages))

from flask import Flask, jsonify, request, send_from_directory

from integrate import normalize

PAGE_SIZE = 24
app = Flask(__name__, static_folder=None)
app.json.ensure_ascii = False

CARD_QUERY = """
    SELECT t.id, t.name, t.kind, t.release_year, t.description, t.image_url,
        (SELECT group_concat(s.name, ' · ') FROM sources s WHERE EXISTS
            (SELECT 1 FROM listings l WHERE l.title_id=t.id AND l.source_id=s.id)) platforms,
        (SELECT g.name FROM title_genres tg JOIN genres g ON g.id=tg.genre_id
            WHERE tg.title_id=t.id ORDER BY g.name LIMIT 1) genre,
        (SELECT COUNT(DISTINCT l.source_id) FROM listings l WHERE l.title_id=t.id) source_count,
        (SELECT MIN(l.price_minor) FROM listings l WHERE l.title_id=t.id
            AND l.currency='RUB') minimum_price_minor,
        (SELECT l.rating FROM listings l WHERE l.title_id=t.id AND l.rating IS NOT NULL
            ORDER BY l.source_id, l.id LIMIT 1) rating,
        (SELECT l.runtime_min FROM listings l WHERE l.title_id=t.id AND l.runtime_min IS NOT NULL
            ORDER BY l.source_id, l.id LIMIT 1) runtime_min
    FROM titles t
"""


def connect():
    path = Path(os.environ.get("CATALOG_DB", ROOT / "data" / "kinopolka.sqlite3")).resolve()
    if not path.is_file():
        return None
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def search(db, params):
    entered = params.get("q", [""])[0][:200].strip()
    query = normalize(entered)
    conditions, values = [], []
    tokens = query.split()
    title_only = params.get("scope", ["all"])[0] == "title"
    if entered and not query:
        conditions.append("0")
    elif len(tokens) > 1 and all(token.isdecimal() for token in tokens):
        conditions.append("(' ' || fold_title(t.name) || ' ') LIKE ?")
        values.append(f"% {query} %")
    elif title_only:
        for token in tokens:
            conditions.append("instr(' ' || fold_title(t.name) || ' ', ?) > 0")
            values.append(f" {token} ")
    else:
        for token in tokens:
            conditions.append("t.search_text LIKE ?")
            values.append(f"%{token}%")
    kind = params.get("kind", [""])[0]
    if kind in {"movie", "series"}:
        conditions.append("t.kind = ?")
        values.append(kind)
    source = params.get("source", [""])[0]
    if source:
        conditions.append("""EXISTS (
            SELECT 1 FROM listings l JOIN sources s ON s.id=l.source_id
            WHERE l.title_id=t.id AND s.slug=?
        )""")
        values.append(source)
    if query:
        db.create_function("fold_title", 1, normalize, deterministic=True)
    where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
    total = db.execute("SELECT COUNT(*) FROM titles t" + where, values).fetchone()[0]
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page_param = params.get("page", ["1"])[0]
    page = min(pages, max(1, int(page_param) if re.fullmatch(r"[0-9]{1,6}", page_param) else 1))
    relevance, ranking_values = "", []
    if query:
        relevance = "CASE WHEN fold_title(t.name) = ? THEN 0 WHEN fold_title(t.name) LIKE ? THEN 1 ELSE 2 END, "
        ranking_values = [query, f"%{query}%"]
    result = db.execute(CARD_QUERY + where + """
        ORDER BY """ + relevance + """source_count DESC, (t.image_url IS NOT NULL) DESC, t.release_year DESC,
                 t.name COLLATE NOCASE, t.id
        LIMIT ? OFFSET ?
    """, [*values, *ranking_values, PAGE_SIZE, (page - 1) * PAGE_SIZE])
    return {"results": [dict(row) for row in result], "total": total,
            "page": page, "pages": pages}


def detail(db, title_id):
    title = db.execute(CARD_QUERY + " WHERE t.id = ?", (title_id,)).fetchone()
    if title is None:
        return None
    listings = db.execute("""
        SELECT s.name source, s.slug, l.source_title, l.url, l.price_minor, l.currency,
               l.collected_at, l.language, l.runtime_min, l.rating, l.link_kind
        FROM listings l JOIN sources s ON s.id=l.source_id
        WHERE l.title_id=? ORDER BY s.name, l.id
    """, (title_id,))
    genres = db.execute("""
        SELECT g.name FROM title_genres tg JOIN genres g ON g.id=tg.genre_id
        WHERE tg.title_id=? ORDER BY g.name
    """, (title_id,))
    directors = db.execute("""
        SELECT d.name FROM title_directors td JOIN directors d ON d.id=td.director_id
        WHERE td.title_id=? ORDER BY d.name
    """, (title_id,))
    return dict(title) | {"listings": [dict(row) for row in listings],
                          "genres": [row[0] for row in genres],
                          "directors": [row[0] for row in directors]}


def catalog_stats(db):
    sources = db.execute("""
        SELECT s.slug, s.name, s.website, COUNT(l.id) AS count
        FROM sources s LEFT JOIN listings l ON s.id=l.source_id GROUP BY s.id
        ORDER BY s.id
    """)
    return {
        "titles": db.execute("SELECT COUNT(*) FROM titles").fetchone()[0],
        "shared": db.execute("""
            SELECT COUNT(*) FROM (
                SELECT title_id FROM listings GROUP BY title_id
                HAVING COUNT(DISTINCT source_id)>1
            )
        """).fetchone()[0],
        "sources": [dict(row) for row in sources],
    }


@app.get("/")
@app.get("/film/<int:title_id>")
def index(title_id=None):
    return send_from_directory(ROOT / "static", "index.html")


@app.get("/app.js")
@app.get("/style.css")
def assets():
    return send_from_directory(ROOT / "static", request.path.lstrip("/"))


def catalog_response(query):
    connection = connect()
    if connection is None:
        return jsonify(error="Каталог пока не готов. Начните со сборки базы."), 503
    with closing(connection) as db:
        value = query(db)
    if value is None:
        return jsonify(error="Карточка не найдена."), 404
    return jsonify(value)


@app.get("/search")
def search_route():
    return catalog_response(lambda db: search(db, request.args.to_dict(flat=False)))


@app.get("/stats")
def stats_route():
    return catalog_response(catalog_stats)


@app.get("/product/<int(min=1, max=999999999999):title_id>")
def product_route(title_id):
    return catalog_response(lambda db: detail(db, title_id))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    app.run(host=args.host, port=args.port)
