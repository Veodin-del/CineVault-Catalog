#!/usr/bin/env python3
"""
CineVault Auto-Catalog Updater (GitHub Actions)
------------------------------------------------
Laeuft woechentlich vollautomatisch auf GitHubs Servern (0% Akkuverbrauch am Handy!).
- Entdeckt neue & beliebte Filme und Serien (Apple iTunes DE + IMDb + TVMaze)
- Uebersetzt / verifiziert deutsche Titel ueber Wikidata / Wikipedia DE
- Aktualisiert laufend die echten IMDb-Kritikwertungen bestehender & neuer Titel
- Schreibt catalog.json atomar und sicher (verliert bei API-Ausfaellen nie Daten)
"""

import datetime
import json
import os
import pathlib
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
CATALOG_PATH = ROOT / "catalog.json"
SEED_PATH = ROOT / "builtin_seed.json"

USER_AGENT = "CineVaultAutoCatalog/1.0 (https://github.com/; non-commercial personal archive)"
MAX_NEW_ITEMS = 250
RATINGS_PER_RUN = 480 if os.environ.get('FULL_REFRESH') == '1' else 160  # Manual dispatch refreshes all 480 titles + verified vertical posters + cast!


def norm_key(text: str) -> str:
    s = unicodedata.normalize("NFD", str(text or "").lower())
    s = re.sub(r"[\u0300-\u036f]", "", s)
    s = s.replace("ä", "a").replace("ö", "o").replace("ü", "u").replace("ß", "ss")
    s = re.sub(r"[–—\-:,.'’\"!?·()\[\]/&]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def http_get_json(url: str, timeout: int = 12):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except Exception:
        return None


def map_genre(raw_text: str) -> str:
    g = norm_key(raw_text)
    if re.search(r"anim|anime|cartoon|zeichentrick", g):
        return "Animation & Anime"
    if re.search(r"sci fi|science fiction|cyberpunk|space|dystop", g):
        return "Sci-Fi & Cyberpunk"
    if re.search(r"horror|mystery|slasher|supernatural|grusel", g):
        return "Horror & Mystery"
    if re.search(r"fantasy|magic|epos|adventure fantasy", g):
        return "Fantasy & Epos"
    if re.search(r"war|history|krieg|geschichte|histor", g):
        return "Krieg & Geschichte"
    if re.search(r"comed|komod|satir|sitcom|humor", g):
        return "Komödie & Satire"
    if re.search(r"thriller|crime|krimi|noir|detective|gangster", g):
        return "Thriller & Krimi"
    if re.search(r"action|adventure|abenteuer|western|superhero", g):
        return "Action & Abenteuer"
    return "Drama & Biografie"


def map_imdb_type(raw_type: str) -> str:
    t = str(raw_type or "").lower()
    if any(k in t for k in ("tvseries", "tvminiseries", "series", "show")):
        return "SERIE"
    if any(k in t for k in ("movie", "tvmovie", "feature")):
        return "FILM"
    return ""


def resize_imdb_poster(url: str) -> str:
    if not url:
        return ""
    u = str(url).strip()
    if "m.media-amazon.com/images/" in u:
        return re.sub(r"\._V1_[^.]*\.(jpg|png|webp)$", "._V1_UX600_.jpg", u, flags=re.I)
    return u


def upgrade_itunes_poster(url: str, is_series: bool) -> str:
    if not url:
        return ""
    target = "600x600bb.jpg" if is_series else "600x900bb.jpg"
    return re.sub(r"\d+x\d+bb[^./]*\.(jpg|png|webp)$", target, str(url), flags=re.I)


def iso_to_german_date(iso_str: str, fallback_year: int) -> str:
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", str(iso_str or "").strip())
    if m:
        return f"{m.group(3)}.{m.group(2)}.{m.group(1)}"
    return f"01.01.{fallback_year}"


def resolve_german_title_via_wikidata(imdb_id: str, fallback_title: str) -> str:
    """Resolves official German title via Wikidata using exact IMDb ID (P345) if available."""
    if not imdb_id or not imdb_id.startswith("tt"):
        return fallback_title
    sparql = f"""
    SELECT ?deLabel ?deWikiTitle WHERE {{
      ?item wdt:P345 "{imdb_id}" .
      OPTIONAL {{ ?item rdfs:label ?deLabel . FILTER(LANG(?deLabel) = "de") }}
      OPTIONAL {{
        ?article schema:about ?item ;
                 schema:isPartOf <https://de.wikipedia.org/> ;
                 schema:name ?deWikiTitle .
      }}
    }} LIMIT 1
    """
    url = "https://query.wikidata.org/sparql?format=json&query=" + urllib.parse.quote(sparql)
    data = http_get_json(url, timeout=8)
    try:
        bindings = data.get("results", {}).get("bindings", [])
        if bindings:
            row = bindings[0]
            raw = (row.get("deLabel", {}) or {}).get("value") or (row.get("deWikiTitle", {}) or {}).get("value") or ""
            raw = re.sub(
                r"\s*\((?:Film(?:,[^)]*)?|\d{4}|Fernsehserie(?:,[^)]*)?|Miniserie|Webserie|Animeserie)\)\s*$",
                "",
                raw,
                flags=re.I,
            ).strip()
            if raw:
                return raw
    except Exception:
        pass
    return fallback_title


def fetch_imdb_by_id(imdb_id: str):
    if not imdb_id or not imdb_id.startswith("tt"):
        return None
    return http_get_json(f"https://api.imdbapi.dev/titles/{urllib.parse.quote(imdb_id)}", timeout=10)


def search_imdb_best_match(query: str, target_year: int, target_type: str):
    url = f"https://api.imdbapi.dev/search/titles?query={urllib.parse.quote(query)}&limit=8"
    data = http_get_json(url, timeout=10)
    if not data or not isinstance(data.get("titles"), list):
        return None
    q_key = norm_key(query)
    best, best_score = None, -1
    for t in data["titles"]:
        if not isinstance(t, dict) or not str(t.get("id", "")).startswith("tt"):
            continue
        m_type = map_imdb_type(t.get("type", ""))
        if target_type and m_type and m_type != target_type:
            continue
        p_key = norm_key(t.get("primaryTitle", ""))
        o_key = norm_key(t.get("originalTitle", ""))
        yr = int(t.get("startYear") or 0)
        sc = 0
        if p_key == q_key or o_key == q_key:
            sc += 80
        elif q_key in p_key or q_key in o_key:
            sc += 40
        if target_year and yr:
            diff = abs(yr - target_year)
            if diff == 0:
                sc += 45
            elif diff <= 1:
                sc += 30
            elif diff <= 2:
                sc += 12
            else:
                sc -= 25
        votes = int((t.get("rating") or {}).get("voteCount") or 0)
        if votes >= 10000:
            sc += 18
        elif votes >= 1000:
            sc += 8
        if sc > best_score:
            best_score = sc
            best = t
    return best if best_score >= 55 else None


def discover_itunes_de_movies(limit: int = 35):
    """Fetch top / trending German movies from Apple iTunes DE RSS."""
    out = []
    rss_urls = [
        f"https://itunes.apple.com/de/rss/topmovies/limit={limit}/json",
    ]
    for u in rss_urls:
        data = http_get_json(u, timeout=12)
        entries = (data or {}).get("feed", {}).get("entry", [])
        if not isinstance(entries, list):
            continue
        for e in entries:
            title = ((e.get("im:name") or {}).get("label") or "").strip()
            if not title:
                continue
            rel_raw = ((e.get("im:releaseDate") or {}).get("label") or "")
            yr_m = re.match(r"^(\d{4})", rel_raw)
            yr = int(yr_m.group(1)) if yr_m else datetime.datetime.utcnow().year
            if yr < 2023:
                continue
            imgs = e.get("im:image") or []
            art = imgs[-1].get("label", "") if isinstance(imgs, list) and imgs else ""
            genre_raw = ((e.get("category") or {}).get("attributes") or {}).get("label", "")
            director = ((e.get("im:artist") or {}).get("label") or "").strip()
            out.append({
                "title": title,
                "originalTitle": "",
                "year": yr,
                "releaseDate": iso_to_german_date(rel_raw, yr),
                "type": "FILM",
                "genre": map_genre(genre_raw),
                "streaming": "Kino" if yr >= datetime.datetime.utcnow().year else "4K / Blu-ray",
                "streams": ["Kino", "4K / Blu-ray", "Apple TV+"],
                "director": director,
                "runtime": "",
                "critic": 0.0,
                "coverUrl": upgrade_itunes_poster(art, False),
                "tags": norm_key(f"{genre_raw},neuheit,{yr}"),
                "pack": "core",
            })
    return out


def discover_imdb_trending_titles():
    """Fetch popular recent movies & series (2024-2027) directly from api.imdbapi.dev."""
    out = []
    cur_year = datetime.datetime.utcnow().year
    queries = [
        f"https://api.imdbapi.dev/titles?types=MOVIE&startYear={cur_year - 1}&endYear={cur_year + 1}&minVoteCount=15000&minAggregateRating=7.0&sortBy=SORT_BY_POPULARITY&sortOrder=ASC&limit=25",
        f"https://api.imdbapi.dev/titles?types=TV_SERIES&types=TV_MINI_SERIES&startYear={cur_year - 1}&endYear={cur_year + 1}&minVoteCount=8000&minAggregateRating=7.4&sortBy=SORT_BY_POPULARITY&sortOrder=ASC&limit=20",
    ]
    for url in queries:
        data = http_get_json(url, timeout=14)
        titles = (data or {}).get("titles") or []
        if not isinstance(titles, list):
            continue
        for t in titles:
            imdb_id = str(t.get("id") or "")
            if not imdb_id.startswith("tt"):
                continue
            m_type = map_imdb_type(t.get("type", ""))
            if not m_type:
                continue
            orig = (t.get("originalTitle") or t.get("primaryTitle") or "").strip()
            primary = (t.get("primaryTitle") or orig).strip()
            if not primary:
                continue
            yr = int(t.get("startYear") or cur_year)
            rating_obj = t.get("rating") or {}
            rating = float(rating_obj.get("aggregateRating") or 0.0)
            if rating < 6.8:
                continue
            genres = t.get("genres") or []
            rt_sec = t.get("runtimeSeconds")
            rt = f"{round(int(rt_sec) / 60)} Min." if rt_sec else ("Serie" if m_type == "SERIE" else "")
            p_img = t.get("primaryImage") or {}
            pw, ph = int(p_img.get("width") or 0), int(p_img.get("height") or 0)
            poster = resize_imdb_poster(p_img.get("url", "")) if (ph == 0 or pw == 0 or (pw / ph) <= 0.92) else ""
            stars_raw = t.get("stars") or []
            cast_names = [str(st.get("displayName") or st.get("name") or "").strip() for st in stars_raw if isinstance(st, dict)]
            cast_names = [n for n in cast_names if n][:5]
            out.append({
                "imdbId": imdb_id,
                "title": primary,
                "originalTitle": orig,
                "year": yr,
                "releaseDate": f"01.01.{yr}",
                "type": m_type,
                "genre": map_genre(" ".join(genres)),
                "streaming": "Netflix" if m_type == "SERIE" else "Kino",
                "streams": ["Netflix", "Prime Video"] if m_type == "SERIE" else ["Kino", "4K / Blu-ray"],
                "director": "",
                "cast": cast_names,
                "runtime": rt,
                "critic": round(rating, 1),
                "coverUrl": poster,
                "tags": norm_key(",".join(genres) + f",neuheit,{yr}"),
                "pack": "core",
                "_needsGermanTitle": True,
            })
        time.sleep(0.4)
    return out


def discover_tvmaze_new_series():
    """Fetch high-rated recent series from TVMaze."""
    out = []
    cur_year = datetime.datetime.utcnow().year
    for page in (0, 1):
        data = http_get_json(f"https://api.tvmaze.com/shows?page={page}", timeout=12)
        if not isinstance(data, list):
            continue
        for sh in data:
            prem = str(sh.get("premiered") or "")
            if not prem or len(prem) < 4:
                continue
            yr = int(prem[:4])
            avg = float((sh.get("rating") or {}).get("average") or 0.0)
            if yr < cur_year - 1 or avg < 7.8:
                continue
            name = (sh.get("name") or "").strip()
            if not name:
                continue
            img = sh.get("image") or {}
            poster = img.get("original") or img.get("medium") or ""
            net = ((sh.get("webChannel") or {}).get("name") or (sh.get("network") or {}).get("name") or "Netflix")
            stream = (
                "Netflix" if re.search(r"netflix", net, re.I)
                else "Prime Video" if re.search(r"amazon|prime", net, re.I)
                else "Disney+" if re.search(r"disney|hulu|fx", net, re.I)
                else "Apple TV+" if re.search(r"apple", net, re.I)
                else "WOW / Sky" if re.search(r"hbo|max|sky|showtime", net, re.I)
                else "Paramount+" if re.search(r"paramount", net, re.I)
                else "Netflix"
            )
            imdb_id = str((sh.get("externals") or {}).get("imdb") or "")
            genres = sh.get("genres") or []
            out.append({
                "imdbId": imdb_id,
                "title": name,
                "originalTitle": name,
                "year": yr,
                "releaseDate": iso_to_german_date(prem, yr),
                "type": "SERIE",
                "genre": map_genre(" ".join(genres)),
                "streaming": stream,
                "streams": [stream],
                "director": "",
                "runtime": "Serie",
                "critic": round(avg, 1),
                "coverUrl": poster,
                "tags": norm_key(",".join(genres) + f",serie,{yr}"),
                "pack": "core",
                "_needsGermanTitle": bool(imdb_id),
            })
        time.sleep(0.3)
    return out[:20]


def load_existing_catalog():
    if CATALOG_PATH.exists():
        try:
            data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {
        "schemaVersion": 1,
        "updatedAt": "",
        "refreshCursor": 0,
        "criticOverrides": {},
        "newItems": [],
    }


def main():
    seed = json.loads(SEED_PATH.read_text(encoding="utf-8")) if SEED_PATH.exists() else []
    catalog = load_existing_catalog()
    overrides = catalog.get("criticOverrides") if isinstance(catalog.get("criticOverrides"), dict) else {}
    new_items = catalog.get("newItems") if isinstance(catalog.get("newItems"), list) else []
    cursor = int(catalog.get("refreshCursor") or 0)

    # Build deduplication index of all built-in + already stored new items
    known_title_keys = set()
    known_imdb_ids = set()

    for s in seed:
        known_title_keys.add((norm_key(s["title"]), s["type"]))
        known_title_keys.add((norm_key(s["originalTitle"]), s["type"]))
        ov = overrides.get(s["id"])
        if isinstance(ov, dict) and ov.get("imdbId"):
            known_imdb_ids.add(ov["imdbId"])

    new_by_id = {}
    for it in new_items:
        if not isinstance(it, dict) or not it.get("id"):
            continue
        new_by_id[it["id"]] = it
        known_title_keys.add((norm_key(it.get("title", "")), it.get("type", "FILM")))
        if it.get("originalTitle"):
            known_title_keys.add((norm_key(it["originalTitle"]), it.get("type", "FILM")))
        if it.get("imdbId"):
            known_imdb_ids.add(it["imdbId"])

    # ------------------------------------------------------------------
    # PHASE 1: Refresh IMDb critic ratings for a rotating slice of built-in titles
    # ------------------------------------------------------------------
    refreshed_count = 0
    if seed:
        total_seed = len(seed)
        start_idx = cursor % total_seed
        batch = [seed[(start_idx + offset) % total_seed] for offset in range(min(RATINGS_PER_RUN, total_seed))]
        for item in batch:
            sid = item["id"]
            existing_ov = overrides.get(sid) if isinstance(overrides.get(sid), dict) else {}
            imdb_id = existing_ov.get("imdbId") or ""
            info = None
            if imdb_id:
                info = fetch_imdb_by_id(imdb_id)
            else:
                info = search_imdb_best_match(item["originalTitle"], item["year"], item["type"])
                if not info and norm_key(item["title"]) != norm_key(item["originalTitle"]):
                    info = search_imdb_best_match(item["title"], item["year"], item["type"])
            if info and isinstance(info, dict):
                r_val = (info.get("rating") or {}).get("aggregateRating")
                found_id = info.get("id") or imdb_id
                entry = dict(existing_ov)
                updated_any = False
                if isinstance(r_val, (int, float)) and 1.0 <= float(r_val) <= 10.0:
                    entry["critic"] = round(float(r_val), 1)
                    updated_any = True
                if found_id and str(found_id).startswith("tt"):
                    entry["imdbId"] = found_id
                    known_imdb_ids.add(found_id)
                p_img = info.get("primaryImage") or {}
                p_url = resize_imdb_poster(p_img.get("url", ""))
                pw, ph = int(p_img.get("width") or 0), int(p_img.get("height") or 0)
                if p_url and (ph == 0 or pw == 0 or (pw / ph) <= 0.92):
                    entry["coverUrl"] = p_url
                    updated_any = True
                stars_raw = info.get("stars") or []
                if isinstance(stars_raw, list) and stars_raw:
                    cast_names = [str(st.get("displayName") or st.get("name") or "").strip() for st in stars_raw if isinstance(st, dict)]
                    cast_names = [n for n in cast_names if n][:5]
                    if cast_names:
                        entry["cast"] = cast_names
                        updated_any = True
                if updated_any:
                    overrides[sid] = entry
                    refreshed_count += 1
            time.sleep(0.28)
        cursor = (start_idx + len(batch)) % total_seed

    # ------------------------------------------------------------------
    # PHASE 2: Discover fresh & trending Movies / Series (DE + IMDb + TVMaze)
    # ------------------------------------------------------------------
    candidates = []
    candidates.extend(discover_itunes_de_movies(30))
    candidates.extend(discover_imdb_trending_titles())
    candidates.extend(discover_tvmaze_new_series())

    added_count = 0
    for cand in candidates:
        c_type = cand.get("type", "FILM")
        t_key = (norm_key(cand.get("title", "")), c_type)
        o_key = (norm_key(cand.get("originalTitle", "")), c_type) if cand.get("originalTitle") else None
        imdb_id = cand.get("imdbId") or ""

        if imdb_id and imdb_id in known_imdb_ids:
            continue
        if t_key in known_title_keys or (o_key and o_key in known_title_keys):
            continue

        # Enrich Apple DE movies with real IMDb rating + ID
        if not imdb_id or not cand.get("critic"):
            match = search_imdb_best_match(cand["title"], cand["year"], c_type)
            if match:
                imdb_id = match.get("id") or ""
                if imdb_id and imdb_id in known_imdb_ids:
                    continue
                m_orig = match.get("originalTitle") or match.get("primaryTitle") or ""
                if m_orig and (norm_key(m_orig), c_type) in known_title_keys:
                    continue
                r_val = (match.get("rating") or {}).get("aggregateRating")
                if isinstance(r_val, (int, float)) and float(r_val) > 0:
                    cand["critic"] = round(float(r_val), 1)
                if m_orig and not cand.get("originalTitle"):
                    cand["originalTitle"] = m_orig
                if not cand.get("coverUrl"):
                    cand["coverUrl"] = resize_imdb_poster((match.get("primaryImage") or {}).get("url", ""))
                if not cand.get("runtime") and match.get("runtimeSeconds"):
                    cand["runtime"] = f"{round(int(match['runtimeSeconds']) / 60)} Min."
            time.sleep(0.25)

        # Quality filter: only keep well-rated releases (>= 6.8) or upcoming highlights
        cur_year = datetime.datetime.utcnow().year
        if float(cand.get("critic") or 0) < 6.8 and int(cand.get("year") or 0) <= cur_year:
            continue

        # Resolve German title for IMDb/TVMaze discoveries
        if cand.pop("_needsGermanTitle", False) and imdb_id:
            de_name = resolve_german_title_via_wikidata(imdb_id, cand["title"])
            if (norm_key(de_name), c_type) in known_title_keys:
                continue
            cand["title"] = de_name
            time.sleep(0.2)

        item_id = f"cv_auto_{imdb_id}" if imdb_id else f"cv_auto_{re.sub(r'[^a-z0-9]+', '_', norm_key(cand['title']))[:28]}_{cand['year']}"
        cand["id"] = item_id
        if imdb_id:
            cand["imdbId"] = imdb_id
            known_imdb_ids.add(imdb_id)
        if not cand.get("critic"):
            cand["critic"] = 7.5
        cand.pop("_needsGermanTitle", None)

        new_by_id[item_id] = cand
        known_title_keys.add((norm_key(cand["title"]), c_type))
        if cand.get("originalTitle"):
            known_title_keys.add((norm_key(cand["originalTitle"]), c_type))
        added_count += 1
        if added_count >= 35:
            break

    # Refresh ratings for previously discovered newItems (up to 20 per run)
    for it in list(new_by_id.values())[:20]:
        if it.get("imdbId"):
            info = fetch_imdb_by_id(it["imdbId"])
            r_val = (info or {}).get("rating", {}).get("aggregateRating") if isinstance(info, dict) else None
            if isinstance(r_val, (int, float)) and 1.0 <= float(r_val) <= 10.0:
                it["critic"] = round(float(r_val), 1)
            time.sleep(0.2)

    # Sort new items: newest & highest rated first, cap at MAX_NEW_ITEMS
    final_new = sorted(
        new_by_id.values(),
        key=lambda x: (int(x.get("year") or 0), float(x.get("critic") or 0)),
        reverse=True,
    )[:MAX_NEW_ITEMS]

    out_payload = {
        "schemaVersion": 1,
        "updatedAt": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "refreshCursor": cursor,
        "stats": {
            "builtinRatingsTracked": len(overrides),
            "newTitlesCount": len(final_new),
            "lastRunRefreshed": refreshed_count,
            "lastRunAdded": added_count,
        },
        "criticOverrides": overrides,
        "newItems": final_new,
    }

    tmp_path = CATALOG_PATH.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(out_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(CATALOG_PATH)
    print(f"Done! Refreshed {refreshed_count} critic ratings, added {added_count} new titles (total new={len(final_new)}, tracked overrides={len(overrides)}).")


if __name__ == "__main__":
    main()
