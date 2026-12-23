import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

SOURCES = [
    ("🇺🇦 Україна", "https://iptv-org.github.io/iptv/countries/ua.m3u"),
    ("🇺🇦 Україна", "https://iptv-org.github.io/iptv/languages/ukr.m3u"),
    ("🇵🇱 Польща", "https://iptv-org.github.io/iptv/countries/pl.m3u"),
]

EPG_URL = "https://iptv-org.github.io/epg/guides/ua.xml"

# Чорний список: окупанти, росія, пропаганда та радіо
BLACKLIST_KEYWORDS = [
    "новоросія", "новороссия", "novorossiya", "novoros", "днр", "лнр", "dnr", "lnr",
    "оплот", "oplot", "оплот тв", "oplot tv", "юнион", "union tv", "луганск", "донецк",
    "донбасс", "крым 24", "крим 24", "таврия", "за!tv", "za!tv", "мариуполь 24", "first republic",
    "россия", "росія", "russia", "ртр", "нтв", "звезда", "царьград", "соловьев",
    "первый канал", "рбк", "рен тв", "ren tv", "стс", "тнт", "пятница", "домашний",
    "спас", "твц", "пятый канал", "матч тв", "карусель", "москва 24", "мир 24",
    "radio", "радіо", "радио", " fm", ".fm", "fm ", "hit fm", "lux fm", "наше радіо",
]

UA_MOVIE_KEYWORDS = [
    "фільм", "кіно", "cinema", "movie", "serial", "серіал", "tv1000", "megogo",
    "enter-фільм", "enter-film", "cine+", "hollywood", "paramount", "vip ", "комедія", "бойовик"
]

PL_MOVIE_KEYWORDS = [
    "film", "kino", "cinema", "movie", "serial", "axn", "hbo", "canal+", "stopklatka", "aleph"
]

OUTPUT_FILE = "my_iptv.m3u"
FFPROBE_TIMEOUT = 8  # секунд на перевірку одного каналу
MAX_WORKERS = 10     # для ffprobe краще не ставити забагато одночасно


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
    if any(bad in haystack for bad in BLACKLIST_KEYWORDS):
        return True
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


def is_video_stream_alive(channel: dict) -> bool:
    """Перевіряє через ffprobe, чи є в потоці РЕАЛЬНЕ живе відео."""
    url = channel["url"]
    cmd = [
        "ffprobe",
        "-v", "error",
        "-user_agent", "Mozilla/5.0",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name",
        "-of", "csv=p=0",
        url,
    ]
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=FFPROBE_TIMEOUT,
            text=True,
        )
        # Якщо ffprobe повернув назву відеокодека (наприклад, h264 або hevc) — канал живий!
        return res.returncode == 0 and bool(res.stdout.strip())
    except (subprocess.TimeoutExpired, FileNotFoundError):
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
    print(f"\nУнікальних каналів до глибокої перевірки через ffprobe: {len(candidates)}")

    alive_channels = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(is_video_stream_alive, ch): ch for ch in candidates}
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
    print(f"\nГотово за {elapsed} с! Каналів із реальним відео: {len(alive_channels)} -> {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
