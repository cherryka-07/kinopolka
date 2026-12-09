PRAGMA foreign_keys = ON;

CREATE TABLE sources (
    id INTEGER PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    website TEXT NOT NULL
);

CREATE TABLE titles (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'series')),
    release_year INTEGER CHECK (release_year BETWEEN 1870 AND 2100),
    description TEXT,
    image_url TEXT,
    imdb_id TEXT UNIQUE,
    match_method TEXT NOT NULL CHECK (match_method IN ('imdb', 'title_year', 'single')),
    search_text TEXT NOT NULL
);

CREATE TABLE listings (
    id INTEGER PRIMARY KEY,
    title_id INTEGER NOT NULL REFERENCES titles(id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    external_id TEXT NOT NULL,
    source_title TEXT NOT NULL,
    url TEXT NOT NULL,
    link_kind TEXT NOT NULL DEFAULT 'title' CHECK (link_kind IN ('title', 'report')),
    price_minor INTEGER CHECK (price_minor >= 0),
    currency TEXT,
    collected_at TEXT NOT NULL,
    description TEXT,
    language TEXT,
    runtime_min INTEGER CHECK (runtime_min > 0),
    rating REAL,
    CHECK ((price_minor IS NULL) = (currency IS NULL)),
    UNIQUE (source_id, external_id)
);

CREATE TABLE genres (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE title_genres (
    title_id INTEGER NOT NULL REFERENCES titles(id) ON DELETE CASCADE,
    genre_id INTEGER NOT NULL REFERENCES genres(id),
    PRIMARY KEY (title_id, genre_id)
);

CREATE TABLE directors (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE title_directors (
    title_id INTEGER NOT NULL REFERENCES titles(id) ON DELETE CASCADE,
    director_id INTEGER NOT NULL REFERENCES directors(id),
    PRIMARY KEY (title_id, director_id)
);

CREATE INDEX titles_kind_year ON titles(kind, release_year DESC, id);
CREATE INDEX titles_year ON titles(release_year DESC, id);
CREATE INDEX listings_title ON listings(title_id, source_id);
CREATE INDEX title_genres_genre ON title_genres(genre_id, title_id);
CREATE INDEX title_directors_director ON title_directors(director_id, title_id);
