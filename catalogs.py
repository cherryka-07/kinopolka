"""Чтение публичных HTML-каталогов Иви и PREMIER."""

import gzip
import hashlib
import json
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from http.client import IncompleteRead
from itertools import chain, zip_longest
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from bs4 import BeautifulSoup

PREMIER = "https://premier.one"
IVI = "https://www.ivi.tv"
IVI_CATEGORY_MAP = "https://www.ivi.ru/sitemap-categories.xml"
KION = "https://kion.ru"
KION_MAP = f"{KION}/sitemap0.xml"


def download(url):
    request = Request(url, headers={
        "User-Agent": "KinopolkaCoursework/1.0",
        "Accept-Encoding": "gzip",
    })
    for attempt in range(2):
        try:
            deadline = time.monotonic() + 35
            with urlopen(request, timeout=20) as response:
                chunks = []
                while chunk := response.read1(65536):
                    if time.monotonic() > deadline:
                        raise TimeoutError("Не удалось прочитать страницу за отведённое время")
                    chunks.append(chunk)
                body = b"".join(chunks)
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    body = gzip.decompress(body)
                return body.decode("utf-8-sig")
        except HTTPError as error:
            if attempt or error.code not in {500, 502, 503, 504}:
                raise
        except (OSError, IncompleteRead):
            if attempt:
                raise
        time.sleep(1)


def safe_page(url, parse, cache=None):
    stored = None
    if cache is not None:
        cache.mkdir(parents=True, exist_ok=True)
        stored = cache / (hashlib.sha256(url.encode()).hexdigest() + ".json")
        if stored.is_file():
            return json.loads(stored.read_text(encoding="utf-8"))
    try:
        value = parse(download(url))
        if stored is not None and value:
            temporary = stored.with_name(stored.stem + "-" + uuid4().hex + ".tmp")
            temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
            temporary.replace(stored)
        return value
    except HTTPError as error:
        if error.code == 429:
            raise RuntimeError(f"Достигнут лимит запросов сайта: {url}") from error
        if stored is not None and error.code in {404, 410}:
            stored.write_text("[]", encoding="utf-8")
        print(f"Пропущена страница {url}: HTTP {error.code}", flush=True)
    except (OSError, IncompleteRead, ValueError, KeyError, IndexError, ET.ParseError) as error:
        print(f"Пропущена страница {url}: {error}", flush=True)
    return []


def nuxt_data(html):
    tag = re.search(r'<script\b[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.DOTALL)
    if not tag:
        raise ValueError("В HTML отсутствуют данные каталога PREMIER")
    return json.loads(tag[1])


def premier_page(html, kind):
    data = nuxt_data(html)
    root = data[data[3]["CATALOG_REQUEST_KEY"]]
    cards = []
    for ref in data[root["cards"]]:
        fields = data[ref]
        card = {key: data[index] for key, index in fields.items() if index >= 0}
        card_type = card.get("type") or {}
        type_name = data[card_type["name"]] if "name" in card_type else ""
        if type_name != kind or not card.get("name") or not card.get("slug"):
            continue
        genres = [data[data[ref]["name"]] for ref in card.get("genres", [])]
        keys = [{key: data[index] for key, index in data[ref].items() if index >= 0}
                for ref in card.get("externalIds", [])]
        imdb = next((row.get("external_id") for row in keys if row.get("code") == "imdb"), None)
        cards.append({
            "external_id": card["slug"], "name": card["name"], "kind": kind,
            "year": card.get("year"), "description": card.get("description"),
            "url": f"{PREMIER}/show/{card['slug']}", "image": card.get("picture"),
            "genres": genres, "rating": card.get("rating") or None, "imdb": imdb,
        })
    return cards


def ivi_state(html):
    marker = re.search(r"window\.__INITIAL_STATE__\s*=\s*", html)
    if not marker:
        raise ValueError("В HTML отсутствуют данные каталога Иви")
    return json.JSONDecoder().raw_decode(html, marker.end())[0]


def ivi_record(row, genres):
    categories = row.get("categories", [])
    kind = {1: "movie", 2: "series"}.get(row.get("kind"))
    if not kind or not row.get("title") or not {14, 15, 17}.intersection(categories):
        return None
    title_id = str(row["id"])
    posters = row.get("posters") or []
    raw_years = row.get("years")
    years = [value for value in raw_years if isinstance(value, int)] if isinstance(raw_years, list) else []
    return {
        "external_id": title_id, "name": row["title"], "kind": kind,
        "year": row.get("year") or min(years, default=None),
        "url": f"{IVI}/watch/{row.get('hru') or title_id}",
        "image": posters[0].get("url") if posters else None,
        "genres": sorted({genres[str(key)]["title"] for key in row.get("genres", [])
                          if str(key) in genres}),
        "description": row.get("description") or row.get("short_description"),
        "rating": row.get("ivi_rating_10") or None,
        "aliases": [name for name in (row.get("orig_title"), row.get("international_title")) if name],
    }


def ivi_page(html):
    state = ivi_state(html)
    content = state["common"]["content"]
    pages = state.get("catalog", {}).get("pages", {})
    ids = chain.from_iterable(page["items"] for page in pages.values()) if pages else content
    return [card for item in ids if str(item) in content
            and (card := ivi_record(content[str(item)], state["genres"]))]


def ivi_page_links(html, base):
    collection = urlsplit(base).path
    bounds = []
    for href in re.findall(r'href=["\x27]([^"\x27]+)', html):
        target = urlsplit(urljoin(base, href))
        page = re.fullmatch(re.escape(collection) + r"/page([0-9]+)", target.path)
        if target.hostname == urlsplit(base).hostname and not target.query and page:
            bounds.append(int(page[1]))
    return [f"{base}/page{page}" for page in range(2, min(max(bounds, default=1), 18) + 1)]


def cached_rows(cache):
    for path in sorted(cache.glob("*.json")):
        for row in json.loads(path.read_text(encoding="utf-8")):
            if isinstance(row, dict) and "external_id" in row:
                yield row


def collect_pages(source, pages, parse, limit, cache, existing=(), budget=None, workers=3):
    records = {row["external_id"]: row for row in existing}
    for row in cached_rows(cache):
        records.setdefault(row["external_id"], row)
    pages = iter(pages)
    empty_batches = 0
    requested = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while len(records) < limit:
            remaining = 6 if budget is None else min(6, budget - requested)
            batch = []
            while len(batch) < remaining and (entry := next(pages, None)):
                key = hashlib.sha256(entry[0].encode()).hexdigest() + ".json"
                if not (cache / key).is_file():
                    batch.append(entry)
            if not batch:
                break
            requested += len(batch)
            jobs = [pool.submit(safe_page, url, lambda body, kind=kind: parse(body, kind), cache)
                    for url, kind in batch]
            previous = len(records)
            for job in jobs:
                for row in job.result():
                    records.setdefault(row["external_id"], row)
            print(f"{source}: {len(records)} уникальных карточек", flush=True)
            empty_batches = empty_batches + 1 if previous == len(records) else 0
            if empty_batches >= 5:
                break
            time.sleep(0.35)
    return list(records.values())[:limit]


def kion_paths(xml):
    root = ET.fromstring(xml)
    paths = []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] != "loc" or not node.text:
            continue
        url = urlsplit(node.text)
        if url.hostname == "kion.ru" and re.fullmatch(r"/(?:film|serial)/[^/]+", url.path):
            paths.append(url.path)
    return list(dict.fromkeys(paths))


def kion_card(html, path):
    state_match = re.search(
        r'<script\b[^>]*id="kion-state"[^>]*>(.*?)</script>', html, re.DOTALL
    )
    if not state_match:
        return []
    state = json.loads(state_match[1])
    slug = path.rsplit("/", 1)[1]
    record = next((value.get("body") for key, value in state.items()
                   if "/api/content/" in key and key.rstrip("/").endswith("/" + slug)), None)
    if not isinstance(record, dict) or not record.get("title"):
        return []
    kind = "movie" if path.startswith("/film/") else "series"
    duration = record.get("contentDuration")
    try:
        minutes = round(int(duration) / 60) if kind == "movie" else None
    except (ValueError, TypeError):
        minutes = None
    return [{
        "external_id": str(record.get("hid") or record.get("gid") or slug),
        "name": record["title"], "kind": kind, "year": record.get("releaseYear"),
        "description": record.get("description") or record.get("shortDescription"),
        "image": record.get("verticalImageUrl") or record.get("imageUrl"),
        "genres": [genre.get("name") or genre.get("title") if isinstance(genre, dict) else genre
                   for genre in (record.get("genres") or [])],
        "directors": [person["name"] for person in (record.get("persons") or [])
                      if person.get("personType") == "DIRECTOR" and person.get("name")],
        "rating": (record.get("ratings") or {}).get("mts"),
        "runtime_min": minutes,
        "aliases": [record["originalTitle"]] if record.get("originalTitle") else [],
        "url": KION + path,
    }]


def kion(limit, cache, existing=(), budget=None):
    paths = safe_page(KION_MAP, kion_paths, cache / "navigation")
    movies = [path for path in paths if path.startswith("/film/")]
    series = [path for path in paths if path.startswith("/serial/")]
    if not movies or not series:
        raise ValueError("Карта каталога КИОН недоступна или пуста")
    pages = ((KION + path, path) for pair in zip_longest(reversed(movies), reversed(series))
             for path in pair if path)
    return collect_pages("КИОН", pages, kion_card, limit, cache, existing, budget, workers=5)


def premier(limit, cache, existing=(), budget=None):
    urls = ((f"{PREMIER}/{section}" + (f"?page={page}" if page > 1 else ""), kind)
            for page in range(1, 45)
            for section, kind in (("movies", "movie"), ("series", "series")))
    return collect_pages("PREMIER", urls, premier_page, limit, cache, existing, budget)


def ivi(limit, cache, existing=(), budget=None):
    print("Иви: открываю карту категорий", flush=True)

    def paths(body):
        xml = ET.fromstring(body)
        return [urlsplit(tag.text).path for tag in xml.iter()
                if tag.tag.rsplit("}", 1)[-1] == "loc" and tag.text]

    candidates = set(safe_page(IVI_CATEGORY_MAP, paths, cache))
    chosen_genres = ("comedy", "drama", "boeviki", "detective", "melodramyi",
                     "fantastic", "thriller", "adventures", "crime", "foreign",
                     "rossijskie", "documentary", "history", "horror", "fantasy",
                     "dlya_vsej_semi", "biography", "anime", "voennye")
    years = ("2021-2025", "2010-2020", "2000-2010", "1990-2000", "1970-1990",
             "2010-2015", "2026", "2025", "2024")
    priority = [f"/{section}/{genre}" + (f"/{year}" if year else "")
                for year in years for genre in chosen_genres for section in ("movies", "series")]
    remaining = sorted(path for path in candidates if re.fullmatch(
        r"/(?:movies|series)/[^/]+(?:/[0-9-]+)?", path) and path not in priority)
    starting_pages = (
        "/movies/comedy", "/series/dramy", "/movies/drama", "/series/comedy",
        "/movies/boeviki", "/series/detective", "/movies/detective", "/series/melodramyi",
        "/movies/melodramy", "/series/misticheskie", "/movies/fantastika",
        "/series/boeviki", "/movies/foreign", "/series/foreign",
        "/movies/documentary", "/series/scifi",
    )
    bases = [IVI + path for path in starting_pages[:10]]
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(safe_page, base, lambda body, base=base: ivi_page_links(body, base),
                            cache / "navigation") for base in bases]
        pages = [result.result() for result in jobs]
    paginated = [urlsplit(url).path for round_of_pages in zip_longest(*pages)
                 for url in round_of_pages if url]
    urls = ((IVI + path, None) for path in dict.fromkeys(chain(
        starting_pages,
        paginated,
        (path for path in priority if not candidates or path in candidates),
        remaining,
    )))
    return collect_pages("Иви", urls, lambda html, _: ivi_page(html), limit, cache, existing, budget)


def enrich_ivi(card, html):
    state = ivi_state(html)
    detail = state["pages"]["watch"]["rawContentInfo"]
    if str(detail.get("id")) != card["external_id"]:
        raise ValueError("Карточка Иви открыла другое произведение")
    updated = ivi_record(detail, state["genres"])
    if not updated:
        return card
    soup = BeautifulSoup(html, "html.parser")
    directors = []
    for role in soup.select(".nbl-fixedSlimPosterBlock__extraItem"):
        if role.get_text(strip=True).lower().replace("ё", "е") != "режиссер":
            continue
        person = role.find_parent("a", href=re.compile(r"^/person/"))
        if person:
            name_parts = person.select(".nbl-fixedSlimPosterBlock__title, .nbl-fixedSlimPosterBlock__secondTitle")
            name = " ".join(part.get_text(" ", strip=True) for part in name_parts)
            if name:
                directors.append(name)
    duration = soup.select_one('[data-test="content-duration"]')
    if duration:
        label = duration.get_text(" ", strip=True)
        hours = re.search(r"(\d+)\s*ч", label)
        minutes = re.search(r"(\d+)\s*мин", label)
        updated["runtime_min"] = 60 * (int(hours[1]) if hours else 0) + (
            int(minutes[1]) if minutes else 0
        )
    updated["directors"] = list(dict.fromkeys(directors))
    return card | {key: value for key, value in updated.items() if value}


def enrich_premier(card, html):
    data = nuxt_data(html)
    index = data[3].get("show-catalog-meta-info-" + card["external_id"])
    if index is None:
        return card
    fields = {key: data[ref] for key, ref in data[index].items() if ref >= 0}
    persons = fields.get("persons") or {}
    directors = []
    for ref in data[persons["persons"]] if "persons" in persons else ():
        person = {key: data[ix] for key, ix in data[ref].items() if ix >= 0}
        role = (person.get("profession") or "").lower().replace("ё", "е")
        if role == "режиссер" and person.get("fullName"):
            directors.append(person["fullName"])
    episode_data = fields.get("videoEpisodes") or {}
    episodes = data[episode_data["result"]] if "result" in episode_data else []
    duration = data[data[episodes[0]]["duration"]] if episodes and "duration" in data[episodes[0]] else None
    details = {
        "year": fields.get("year"),
        "description": fields.get("description"),
        "directors": list(dict.fromkeys(directors)),
        "runtime_min": round(duration / 60) if isinstance(duration, (int, float)) and duration > 0 else None,
    }
    return card | {key: value for key, value in details.items() if value}
