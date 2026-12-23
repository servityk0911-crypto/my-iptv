import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

# Беремо ТІЛЬКИ перевірені списки України та Польщі (світовий movies.m3u прибрали, бо там 90% Індії та сміття)
SOURCES = [
    ("🇺🇦 Україна", "https://iptv-org.github.io/iptv/countries/ua.m3u"),
    ("🇺🇦 Україна", "https://iptv-org.github.io/iptv/languages/ukr.m3u"),
    ("🇵🇱 Польща", "https://iptv-org.github.io/iptv/countries/pl.m3u"),
]

EPG_URL = "https://iptv-org.github.io/epg/guides/ua.xml"

# Жорсткий чорний список: росія, окупанти, пропаганда + радіо
BLACKLIST_KEYWORDS = [
    # Окупанти / пропаганда
    "новоросія", "новороссия", "novorossiya", "novoros", "днр", "лнр", "dnr", "lnr",
    "оплот", "oplot", "юнион", "union tv", "луганск", "донецк", "донбасс",
    "крым 24", "крим 24", "таврия", "за!tv", "za!tv", "мариуполь 24", "first republic",
    # Російські канали
    "россия", "росія", "russia", "ртр", "нтв", "звезда", "царьград", "соловьев",
    "первый канал", "рбк", "рен тв", "ren tv", "стс", "тнт", "пятница", "домашний",
    "спас", "твц", "пятый канал", "матч тв", "карусель", "москва 24", "мир 24",
    # Радіостанції (щоб не було аудіо без відео)
    "radio", "радіо", "радио", " fm", ".fm", "fm ", "hit fm", "lux fm", "наше радіо",
]

# Ключові слова для виділення фільмових каналів в окрему групу
UA_MOVIE_KEYWORDS = [
    "фільм", "кіно", "cinema", "movie", "serial", "серіал", "tv1000", "megogo",
    "enter-фільм", "enter-film", "cine+", "hollywood", "paramount", "vip ", "комедія", "бойовик"
]

PL_MOVIE_KEYWORDS = [
    "film", "kino", "cinema", "movie", "serial", "axn", "hbo", "canal+", "stopklatka", "aleph"
]

OUTPUT_FILE = "my_iptv.m3u"
CHECK_TIMEOUT = 6
MAX_WORKERS = 20


def download_playlist(url: str) -> str:
    try:
        r = requests.get(url, timeout=15)
        r.raise_for_status()
        return r.text
    except requests.RequestException as e:
        print(f"[!] Не вдалося завантажити {url}: {e}")
        return ""


def set_group_title(extinf: str, new_group: str) -> str:
    if 'group-title="' in extinf:
        return re.sub(r'group-title="[^"]*"', f'group-title="{new_group}"', extinf)
    parts = extinf.rsplit(",", 1)
    if len(parts) == 2:
        return f'{parts[0]} group-title="{new_group}",{parts[1]}'
    return extinf


def is_blacklisted(name: str, extinf: str, url: str) -> bool:
    haystack = f"{name} {extinf} {url}".lower()
    # Перевірка чорного списку
    if any(bad in haystack for bad in BLACKLIST_KEYWORDS):
        return True
    # Відсікаємо все, що позначене як .ru домен або /ru/ в посиланні
    if re.search(r'(\.ru(/|$|:)|\b(ru|rus)\b)', url.lower()):
        return True
    return False


def parse_m3u(content: str, default_group: str) -> list[dict]:
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    channels = []
    current_extinf = None

    for line in lines:
        if line.startswith("#EXTINF"):
            current_extinf = line
        elif line.startswith("http") and current_extinf:
            name = current_extinf.split(",")[-1].strip()
            extinf_lower = current_extinf.lower()
            name_lower = name.lower()

            if is_blacklisted(name, current_extinf, line):
                current_extinf = None
                continue

            group = default_group

            if default_group == "🇺🇦 Україна":
                if any(kw in name_lower for kw in UA_MOVIE_KEYWORDS):
                    group = "🎬 Фільми українською"
            elif default_group == "🇵🇱 Польща":
                if any(kw in name_lower for kw in PL_MOVIE_KEYWORDS):
                    group = "🇵🇱 Фільми польською"

            channels.append({
                "extinf": set_group_title(current_extinf, group),
                "group": group,
                "name": name,
                "url": line,
            })
            current_extinf = None
    return channels


def is_stream_alive(channel: dict) -> bool:
    headers = {"User-Agent": "Mozilla/5.0"}
    url = channel["url"]
    try:
        with requests.get(url, headers=headers, timeout=CHECK_TIMEOUT, stream=True) as r:
            if r.status_code not in (200, 206):
                return False

            chunk = next(r.iter_content(chunk_size=2048), b"")
            if not chunk:
                return False

            if ".m3u8" in url.lower() or "mpegurl" in r.headers.get("Content-Type", "").lower():
                text = chunk.decode("utf-8", errors="ignore")
                if "#EXTM3U" not in text:
                    return False

            return True
    except requests.RequestException:
        return False


def main():
    start = time.time()
    print("Завантажую бази каналів...")
    raw_channels = []
    for group_name, url in SOURCES:
        content = download_playlist(url)
        if content:
            parsed = parse_m3u(content, group_name)
            print(f"  + {len(parsed)} каналів із {url} ({group_name})")
            raw_channels.extend(parsed)

    unique_channels = {}
    for ch in raw_channels:
        if ch["url"] not in unique_channels:
            unique_channels[ch["url"]] = ch

    candidates = list(unique_channels.values())
    print(f"\nУнікальних каналів до перевірки: {len(candidates)}")

    alive_channels = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(is_stream_alive, ch): ch for ch in candidates}
        for future in as_completed(futures):
            ch = futures[future]
            if future.result():
                alive_channels.append(ch)

    group_order = {
        "🇺🇦 Україна": 1,
        "🎬 Фільми українською": 2,
        "🇵🇱 Польща": 3,
        "🇵🇱 Фільми польською": 4,
    }
    alive_channels.sort(key=lambda c: (group_order.get(c["group"], 99), c["name"].lower()))

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write(f'#EXTM3U url-tvg="{EPG_URL}"\n')
        for ch in alive_channels:
            f.write(f"{ch['extinf']}\n{ch['url']}\n")

    elapsed = round(time.time() - start, 1)
    print(f"\nГотово за {elapsed} с! Робочих каналів збережено: {len(alive_channels)} -> {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
