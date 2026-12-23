import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

# Джерела відкритих плейлистів (у форматі: "назва групи за замовчуванням", "посилання")
SOURCES = [
    ("🇺🇦 Україна", "https://iptv-org.github.io/iptv/countries/ua.m3u"),
    ("🇺🇦 Україна", "https://iptv-org.github.io/iptv/languages/ukr.m3u"),
    ("🇵🇱 Польща", "https://iptv-org.github.io/iptv/countries/pl.m3u"),
    ("🎬 Фільми (інші)", "https://iptv-org.github.io/iptv/categories/movies.m3u"),
]

# Програма передач (EPG) від iptv-org — плеєри типу TiviMate чи OTT Navigator підхоплять її самі
EPG_URL = "https://iptv-org.github.io/epg/guides/ua.xml"

# Ключові слова для виділення фільмових каналів в окрему групу "🎬 Фільми українською"
UA_MOVIE_KEYWORDS = [
    "фільм", "кіно", "cinema", "movie", "serial", "серіал", "hd", "tv1000", "megogo",
    "cine", "enter-фільм", "нло", "2+2", "paramount", "hollywood", "bollywood", "vip"
]

# Додатковий фільтр для загальних фільмових каналів (щоб не тягнуло 500 екзотичних мов)
# Залишаємо лише ті, де є українська, англійська або польська
ALLOW_OTHER_MOVIES_LANG = ["ukr", "ua", "pol", "pl"]

OUTPUT_FILE = "my_iptv.m3u"
CHECK_TIMEOUT = 5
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
    """Акуратно підміняє або додає group-title="..." у рядок #EXTINF."""
    if 'group-title="' in extinf:
        return re.sub(r'group-title="[^"]*"', f'group-title="{new_group}"', extinf)
    # Якщо group-title ще не було — вставляємо перед останньою комою
    parts = extinf.rsplit(",", 1)
    if len(parts) == 2:
        return f'{parts[0]} group-title="{new_group}",{parts[1]}'
    return extinf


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
            group = default_group

            # Якщо це український канал, але в назві чи тегах є натяк на фільми/серіали —
            # перекидаємо його в окрему зручну категорію "🎬 Фільми українською"
            if default_group == "🇺🇦 Україна":
                if any(kw in name_lower or kw in extinf_lower for kw in UA_MOVIE_KEYWORDS):
                    group = "🎬 Фільми українською"

            # Із загального світового списку фільмів залишаємо тільки UA / PL
            if default_group == "🎬 Фільми (інші)":
                if not any(tag in extinf_lower or tag in name_lower for tag in ALLOW_OTHER_MOVIES_LANG):
                    current_extinf = None
                    continue
                if "ukr" in extinf_lower or "ua" in name_lower:
                    group = "🎬 Фільми українською"
                else:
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
    try:
        with requests.get(channel["url"], headers=headers, timeout=CHECK_TIMEOUT, stream=True) as r:
            return r.status_code in (200, 206, 301, 302)
    except requests.RequestException:
        return False


def main():
    start = time.time()
    print("Завантажую відкриті бази каналів...")
    raw_channels = []
    for group_name, url in SOURCES:
        content = download_playlist(url)
        if content:
            parsed = parse_m3u(content, group_name)
            print(f"  + {len(parsed)} каналів із {url} ({group_name})")
            raw_channels.extend(parsed)

    # Прибираємо дублікати за URL
    unique_channels = {}
    for ch in raw_channels:
        if ch["url"] not in unique_channels:
            unique_channels[ch["url"]] = ch

    candidates = list(unique_channels.values())
    print(f"\nУнікальних каналів до перевірки: {len(candidates)}")
    print("Перевіряю, які потоки реально живі...")

    alive_channels = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(is_stream_alive, ch): ch for ch in candidates}
        for future in as_completed(futures):
            ch = futures[future]
            if future.result():
                alive_channels.append(ch)

    # Сортуємо спершу за групами (Україна -> Фільми UA -> Польща -> Фільми PL), потім за алфавітом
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
