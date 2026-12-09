"""Очистка исходных записей, дедупликация и транзакционный импорт SQLite."""

import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
SOURCES = {
    "ivi": ("Иви", "https://www.ivi.tv/movies"),
    "premier": ("PREMIER", "https://premier.one/all"),
    "kion": ("КИОН", "https://kion.ru/"),
}
PRIORITY = {source: index for index, source in enumerate(SOURCES)}
GENRE_NAMES = {
    "боевики": "Боевик", "вестерны": "Вестерн", "военные": "Военный",
    "детективы": "Детектив", "документальные": "Документальный", "драмы": "Драма",
    "исторические": "История", "комедии": "Комедия", "мелодрамы": "Мелодрама",
    "мистические": "Мистика", "музыкальные": "Музыкальный",
    "семейные": "Семейный", "триллеры": "Триллер",
}
NON_GENRES = {"зарубежные", "российские", "советские"}


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_endtag(self, tag):
        if tag in {"p", "div", "li", "br"}:
            self.parts.append(" ")

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.parts.append(" ")


def text(value):
    if isinstance(value, list):
        value = " ".join(str(item) for item in value)
    if not isinstance(value, str):
        return None
    parser = PlainText()
    parser.feed(value)
    parser.close()
    return " ".join("".join(parser.parts).split()) or None


def normalize(value):
    value = unicodedata.normalize("NFKC", value or "").casefold().replace("ё", "е")
    return " ".join(re.sub(r"[\W_]+", " ", value, flags=re.UNICODE).split())


def genre_name(value):
    cleaned = text(value)
    if not cleaned or normalize(cleaned) in NON_GENRES:
        return None
    return GENRE_NAMES.get(normalize(cleaned), cleaned)


def year(value):
    match = re.match(r"^([0-9]{4})(?:-|$)", str(value))
    if match and 1870 <= int(match[1]) <= 2100:
        return int(match[1])
    return None


def runtime(value):
    try:
        minutes = int(float(value))
    except (ValueError, TypeError, OverflowError):
        return None
    return minutes if 0 < minutes <= 1440 else None


def safe_url(value):
    try:
        parts = urlsplit(value or "")
        if parts.scheme == "https" and parts.hostname and not parts.username:
            return value
    except ValueError:
        pass
    return None


@dataclass(frozen=True)
class Entry:
    source: str
    external_id: str
    name: str
    kind: str
    release_year: int | None
    url: str
    collected_at: str
    description: str | None = None
    image: str | None = None
    imdb: str | None = None
    language: str | None = None
    runtime_min: int | None = None
    rating: float | None = None
    aliases: tuple = ()
    genres: tuple = ()
    directors: tuple = ()
    link_kind: str = "title"
    price_minor: int | None = None
    currency: str | None = None

    @property
    def match_key(self):
        return self.kind, normalize(self.name), self.release_year


def imdb_id(value):
    if re.fullmatch(r"tt[0-9]{7,}", value or ""):
        return value
    return None


def adapt(source, row, collected_at):
    name = text(row.get("name"))
    url = safe_url(row.get("url"))
    if not name or not url or row.get("kind") not in {"movie", "series"}:
        return None
    return Entry(
        source, str(row["external_id"]), name, row["kind"], year(row.get("year")),
        url, collected_at, text(row.get("description")), safe_url(row.get("image")),
        imdb_id(row.get("imdb")), text(row.get("language")), runtime(row.get("runtime_min")),
        row.get("rating"), tuple(filter(None, map(text, row.get("aliases", [])))),
        tuple(filter(None, map(genre_name, row.get("genres", [])))),
        tuple(filter(None, map(text, row.get("directors", [])))),
        row.get("link_kind", "title"), row.get("price_minor"), row.get("currency"),
    )


def read_entries(directory, minimum):
    distinct = {}
    counts = Counter()
    for source in SOURCES:
        snapshot = json.loads((directory / f"{source}.json").read_text(encoding="utf-8"))
        for row in snapshot["records"]:
            entry = adapt(source, row, snapshot["collected_at"])
            if entry is not None and (source, entry.external_id) not in distinct:
                distinct[source, entry.external_id] = entry
                counts[source] += 1
        if counts[source] < minimum:
            raise ValueError(f"{source}: после очистки осталось {counts[source]} записей")
    return list(distinct.values())


def group_entries(entries):
    by_imdb = defaultdict(list)
    by_name = defaultdict(list)
    groups = []
    for entry in entries:
        if entry.imdb:
            by_imdb[entry.imdb].append(entry)
        if all(entry.match_key):
            by_name[entry.match_key].append(entry)

    # Допускаем точное совпадение только между разными источниками.
    # При конфликте формата или нескольких IMDb ID оставляем записи раздельно.
    buckets = {}
    for identifier, rows in by_imdb.items():
        if len({row.kind for row in rows}) != 1 or len({row.source for row in rows}) != len(rows):
            continue
        buckets[identifier] = (rows.copy(), "imdb")

    for rows in by_name.values():
        unidentified = [row for row in rows if not row.imdb]
        if not unidentified:
            continue
        ids = {row.imdb for row in rows if row.imdb}
        if len(ids) == 1 and (identifier := next(iter(ids))) in buckets:
            group, method = buckets[identifier]
            merged = group + unidentified
            if len({row.source for row in merged}) == len(merged):
                group.extend(unidentified)
                if len(group) > 1 and len(by_imdb[identifier]) == 1:
                    buckets[identifier] = group, "title_year"
        elif not ids and len(rows) > 1 and len({row.source for row in rows}) == len(rows):
            groups.append((rows, "title_year"))

    groups.extend((rows, method if len(rows) > 1 else "single")
                  for rows, method in buckets.values())
    grouped = {row for rows, _ in groups for row in rows}
    groups.extend(([row], "single") for row in entries if row not in grouped)
    return groups


def populate(db, entries):
    source_ids = {}
    for slug, (name, website) in SOURCES.items():
        source_ids[slug] = db.execute(
            "INSERT INTO sources(slug, name, website) VALUES (?, ?, ?)", (slug, name, website)
        ).lastrowid

    genre_ids = {}
    director_ids = {}
    counts = Counter()
    for rows, method in group_entries(entries):
        rows.sort(key=lambda row: (PRIORITY[row.source], row.external_id))
        main = rows[0]
        description = next((row.description for row in rows if row.description), None)
        image = next((row.image for row in rows if row.image), None)
        release_year = next((row.release_year for row in rows if row.release_year), None)
        identifiers = {row.imdb for row in rows if row.imdb}
        identifier = next(iter(identifiers)) if len(identifiers) == 1 else None
        if identifier and db.execute("SELECT id FROM titles WHERE imdb_id=?", (identifier,)).fetchone():
            identifier = None
        search_text = normalize(" ".join(
            " ".join((row.name, *row.aliases, row.description or "")) for row in rows
        ))
        title_id = db.execute(
            "INSERT INTO titles(name, kind, release_year, description, image_url, imdb_id, "
            "match_method, search_text) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (main.name, main.kind, release_year, description, image, identifier, method, search_text),
        ).lastrowid
        counts[method] += 1
        for genre in sorted({genre for row in rows for genre in row.genres}):
            if genre not in genre_ids:
                genre_ids[genre] = db.execute(
                    "INSERT INTO genres(name) VALUES (?)", (genre,)
                ).lastrowid
            db.execute("INSERT INTO title_genres VALUES (?, ?)", (title_id, genre_ids[genre]))
        for director in sorted({director for row in rows for director in row.directors}):
            if director not in director_ids:
                director_ids[director] = db.execute(
                    "INSERT INTO directors(name) VALUES (?)", (director,)
                ).lastrowid
            db.execute("INSERT INTO title_directors VALUES (?, ?)", (title_id, director_ids[director]))
        for row in rows:
            db.execute(
                "INSERT INTO listings(title_id, source_id, external_id, source_title, url, "
                "collected_at, description, language, runtime_min, rating, link_kind, price_minor, currency) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (title_id, source_ids[row.source], row.external_id, row.name, row.url,
                 row.collected_at, row.description, row.language, row.runtime_min, row.rating,
                 row.link_kind, row.price_minor, row.currency),
            )
    return counts


def build_database(directory, destination, minimum=1001):
    entries = read_entries(directory, minimum)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(f"{destination.stem}-{uuid4().hex}.tmp")
    with closing(sqlite3.connect(temp)) as db:
        db.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
        with db:
            counts = populate(db, entries)
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("SQLite integrity_check завершился с ошибкой")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("Обнаружены несвязанные записи")
    temp.replace(destination)
    print(f"Исходных записей: {len(entries)}; карточек: {sum(counts.values())}; "
          f"способ объединения: {dict(counts)}", flush=True)
