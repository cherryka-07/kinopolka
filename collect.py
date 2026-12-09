"""Импорт карточек Иви, PREMIER и КИОН в SQLite."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from catalogs import enrich_ivi, enrich_premier, ivi, kion, premier, safe_page
from integrate import SOURCES, build_database, normalize

ROOT = Path(__file__).resolve().parent
DATABASE = "kinopolka.sqlite3"
LOADERS = {"ivi": ivi, "premier": premier, "kion": kion}
DETAIL_LOADERS = {"ivi": enrich_ivi, "premier": enrich_premier}


def write_snapshot(directory, source, records):
    directory.mkdir(parents=True, exist_ok=True)
    payload = {"collected_at": datetime.now(timezone.utc).isoformat(), "records": records}
    temporary = directory / f"{source}-{uuid4().hex}.tmp"
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(directory / f"{source}.json")


def read_snapshot(directory, source):
    return json.loads((directory / f"{source}.json").read_text(encoding="utf-8"))["records"]


def enrich(directory, per_source, selected):
    def enrich_source(source):
        records = read_snapshot(directory, source)
        other_names = {
            (row["kind"], normalize(row["name"]))
            for other in SOURCES if other != source and (directory / f"{other}.json").is_file()
            for row in read_snapshot(directory, other)
        }
        pending = [row for row in records if any(
            not row.get(key) for key in ("year", "description", "directors", "runtime_min")
        )]
        pending.sort(key=lambda row: (row["kind"], normalize(row["name"])) not in other_names)
        patches = {}
        cache = directory.parent / "metadata-cache" / source / "v2"
        loader = DETAIL_LOADERS[source]

        def load(row):
            return safe_page(row["url"], lambda html: [loader(row, html)], cache)

        with ThreadPoolExecutor(max_workers=3) as pool:
            candidates = pending[:per_source]
            for offset in range(0, len(candidates), 45):
                try:
                    for results in pool.map(load, candidates[offset:offset + 45]):
                        if results:
                            record = results[0]
                            patches[record["external_id"]] = record
                except RuntimeError as error:
                    print(f"{source}: {error}", flush=True)
                    break
                if patches:
                    write_snapshot(directory, source, [patches.get(row["external_id"], row) for row in records])
                print(f"{source}: обработано {min(offset + 45, len(candidates))} из {len(candidates)} карточек", flush=True)
        if patches:
            write_snapshot(directory, source, [patches.get(row["external_id"], row) for row in records])
        print(f"{source}: сохранено уточнений: {len(patches)}", flush=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(enrich_source, (source for source in selected if source in DETAIL_LOADERS)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--limit", type=int, default=1100)
    parser.add_argument("--source", choices=tuple(SOURCES), action="append",
                        help="обновить только выбранные источники")
    parser.add_argument("--page-budget", type=int, help="до указанного числа новых страниц на источник")
    parser.add_argument("--enrich", type=int, default=0,
                        help="загрузить детали указанного числа карточек Иви и PREMIER")
    operations = parser.add_mutually_exclusive_group()
    operations.add_argument("--offline", action="store_true", help="собрать базу из сохранённых JSON")
    operations.add_argument("--metadata-only", action="store_true", help="уточнить сохранённые карточки без сбора каталога")
    parser.add_argument("--sample", action="store_true", help="разрешить объём ниже 1001 для отладки")
    args = parser.parse_args()
    minimum = args.limit if args.sample else 1001
    if args.limit < max(1, minimum):
        parser.error("--limit должен быть не меньше 1001 без --sample")
    if args.enrich < 0 or (args.page_budget is not None and args.page_budget < 1):
        parser.error("Укажи неотрицательное --enrich и положительное --page-budget")
    if args.offline and args.enrich:
        parser.error("Режим --offline выполняется без сетевых запросов")
    chosen = args.source or SOURCES
    target = ROOT / "data" / "sample" if args.sample and args.data_dir == ROOT / "data" else args.data_dir
    directory = target / "raw"

    def collect(source):
        existing = read_snapshot(directory, source) if (directory / f"{source}.json").is_file() else []
        records = LOADERS[source](max(args.limit, len(existing)), target / "catalog-cache" / source,
                                  existing, args.page_budget)
        write_snapshot(directory, source, records)
        print(f"{source}: сохранено {len(records)} записей", flush=True)

    try:
        if not (args.offline or args.metadata_only):
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(collect, chosen))
        if args.enrich:
            enrich(directory, args.enrich, chosen)
        build_database(directory, target / DATABASE, minimum=minimum)
    except (OSError, ValueError, RuntimeError) as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    main()

