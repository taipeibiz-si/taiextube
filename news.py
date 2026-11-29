"""
台股新聞牆：從 feeds.json 列出的 RSS 抓新聞與部落格標題，產生 docs/news.html。
只保存標題、連結、來源和時間，不轉貼文章內容。

用法：python news.py
"""

import html
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).parent
DATA_FILE = ROOT / "data" / "news.json"
TW = timezone(timedelta(hours=8))
KEEP_DAYS = {"新聞": 3, "部落格": 14, "技術面": 3}  # 各欄保留最近幾天
EXCLUDE_SOURCES = ["Facebook", "Instagram", "YouTube", "Threads", "TikTok"]  # 不是文章的來源
MAX_ITEMS = 800      # 每一欄最多幾則

# 技術面欄位：標題出現這些券商、外資名稱就標出來（前面的名稱優先）
FIRMS = [
    ("摩根士丹利", "摩根士丹利"), ("大摩", "摩根士丹利"), ("Morgan Stanley", "摩根士丹利"),
    ("摩根大通", "摩根大通"), ("小摩", "摩根大通"), ("JPMorgan", "摩根大通"), ("JP Morgan", "摩根大通"),
    ("高盛", "高盛"), ("Goldman", "高盛"), ("美銀", "美銀"), ("美國銀行", "美銀"),
    ("BofA", "美銀"), ("Bank of America", "美銀"), ("花旗", "花旗"), ("Citi", "花旗"),
    ("瑞銀", "瑞銀"), ("UBS", "瑞銀"), ("野村", "野村"), ("Nomura", "野村"),
    ("麥格理", "麥格理"), ("匯豐", "匯豐"), ("HSBC", "匯豐"), ("巴克萊", "巴克萊"),
    ("德意志", "德意志"), ("Deutsche", "德意志"), ("富國", "富國"), ("Wells Fargo", "富國"),
    ("伯恩斯坦", "伯恩斯坦"), ("Bernstein", "伯恩斯坦"), ("杰富瑞", "杰富瑞"), ("Jefferies", "杰富瑞"),
    ("凱基", "凱基"), ("元大", "元大"), ("富邦", "富邦"), ("統一投顧", "統一"), ("統一證", "統一"),
    ("國票", "國票"), ("群益", "群益"), ("永豐", "永豐"), ("兆豐", "兆豐"), ("第一金", "第一金"),
    ("玉山", "玉山"), ("華南", "華南"), ("康和", "康和"), ("台新", "台新"), ("元富", "元富"),
    ("大華", "大華"), ("福邦", "福邦"), ("宏遠", "宏遠"), ("合庫", "合庫"), ("中信", "中信"),
    ("啟發", "啟發投顧"), ("豐銀", "豐銀投顧"), ("摩爾", "摩爾投顧"), ("亞洲投顧", "亞洲投顧"),
    ("券商晨訊", "多家券商"), ("法人", "法人"), ("外資", "外資"),
]


def find_firm(title):
    for key, name in FIRMS:
        if key.lower() in title.lower():
            return name
    return ""

try:
    from curl_cffi import requests as http
    session = http.Session(impersonate="chrome")
except ImportError:
    import requests as http
    session = http.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (compatible; TaiexTubeNews/1.0)"


def fetch(url):
    try:
        r = session.get(url, timeout=20)
        if r.status_code == 200:
            return r.content
        print(f"  HTTP {r.status_code}")
    except Exception as e:  # 連線錯誤
        print(f"  {type(e).__name__}: {str(e)[:120]}")
    return None


def strip_ns(tag):
    return tag.rsplit("}", 1)[-1]


def child(el, name):
    for c in el:
        if strip_ns(c.tag) == name:
            return c
    return None


def text_of(el, name):
    c = child(el, name)
    return (c.text or "").strip() if c is not None and c.text else ""


def parse_time(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        dt = parsedate_to_datetime(s)  # RSS：Tue, 18 Nov 2026 08:00:00 GMT
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))  # Atom：2026-11-18T08:00:00Z
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(TW)


def clean_title(t):
    t = html.unescape(re.sub(r"<[^>]+>", "", t or "")).strip()
    return re.sub(r"\s+", " ", t)


BAD_CHARS = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F]")
BARE_AMP = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)")


def sanitize(raw):
    """很多部落格的 RSS 不太標準（夾雜控制字元、&nbsp; 之類的 HTML 符號），先清乾淨。"""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    text = BAD_CHARS.sub("", text)
    text = BARE_AMP.sub("&amp;", text)
    return re.sub(r"^\s*<\?xml[^>]*\?>", "", text)  # 已經轉成文字，拿掉編碼宣告


def parse_feed(raw, feed):
    """支援 RSS 2.0 和 Atom，回傳 [{title, link, source, time}]。"""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        try:
            root = ET.fromstring(sanitize(raw))
            print("  （格式不標準，已自動修正）")
        except ET.ParseError as e:
            print(f"  格式錯誤：{e}")
            return []
    items = []
    nodes = [n for n in root.iter() if strip_ns(n.tag) in ("item", "entry")]
    for n in nodes:
        title = clean_title(text_of(n, "title"))
        link = text_of(n, "link")
        if not link:  # Atom 的連結放在屬性
            for c in n:
                if strip_ns(c.tag) == "link" and c.get("rel", "alternate") == "alternate":
                    link = c.get("href", "")
                    break
        when = parse_time(text_of(n, "pubDate") or text_of(n, "published")
                          or text_of(n, "updated") or text_of(n, "date"))
        source = feed["name"]
        src_el = child(n, "source")  # Google 新聞會附上原始媒體名稱
        if src_el is not None and (src_el.text or "").strip():
            source = src_el.text.strip()
            if title.endswith(" - " + source):
                title = title[: -len(source) - 3].strip()
        if any(x.lower() in source.lower() for x in EXCLUDE_SOURCES):
            continue
        if title and link and when:
            items.append({"title": title, "link": link, "source": source,
                          "tag": feed.get("tag", ""), "time": when.isoformat()})
    return items


def normalize(title):
    return re.sub(r"[\s\W_]+", "", title).lower()


def collect(kind, feeds, old, exclude_words=(), require_words=()):
    now = datetime.now(TW)
    cutoff = now - timedelta(days=KEEP_DAYS.get(kind, 3))
    merged = {it["link"]: it for it in old}
    for feed in feeds:
        print(f"[{kind}] {feed['name']}")
        raw = fetch(feed["url"])
        if raw is None:
            print("  讀取失敗")
            continue
        got = parse_feed(raw, feed)
        print(f"  取得 {len(got)} 則")
        for it in got:
            merged.setdefault(it["link"], it)
    # 去掉太舊的、時間在未來的、標題重複的（不同媒體轉載同一篇）
    out, seen_titles = [], set()
    for it in sorted(merged.values(), key=lambda x: x["time"], reverse=True):
        t = datetime.fromisoformat(it["time"])
        if t < cutoff or t > now + timedelta(hours=1):
            continue
        if any(w in it["title"] for w in exclude_words):  # 例如選舉新聞
            continue
        if require_words and not any(w.lower() in it["title"].lower() for w in require_words):
            continue  # 技術面欄位：標題要跟技術分析有關
        if kind == "技術面":
            it["firm"] = find_firm(it["title"])
            if re.search(r"費半|費城|SOX|[Ss]emiconductor", it["title"]):
                it["tag"] = "費半"   # 同一篇可能從台股、費半兩邊抓到，用標題判斷比較準
            elif re.search(r"台股|加權|大盤|台指", it["title"]):
                it["tag"] = "台股"
        key = normalize(it["title"])
        if key in seen_titles:
            continue
        seen_titles.add(key)
        out.append(it)
    return out[:MAX_ITEMS]


def main():
    feeds = json.loads((ROOT / "feeds.json").read_text(encoding="utf-8"))
    old = json.loads(DATA_FILE.read_text(encoding="utf-8")) if DATA_FILE.exists() else {}
    data = {
        "news": collect("新聞", feeds.get("news", []), old.get("news", []),
                        feeds.get("news_exclude", [])),
        "blogs": collect("部落格", feeds.get("blogs", []), old.get("blogs", []),
                         feeds.get("blogs_exclude", [])),
        "tech": collect("技術面", feeds.get("tech", []), old.get("tech", []),
                        feeds.get("news_exclude", []), feeds.get("tech_require", [])),
    }
    DATA_FILE.parent.mkdir(exist_ok=True)
    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    page = (ROOT / "news_template.html").read_text(encoding="utf-8")
    page = page.replace("__DATA__", payload).replace(
        "__UPDATED__", datetime.now(TW).strftime("%Y/%m/%d %H:%M"))
    out = ROOT / "docs" / "news.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(page, encoding="utf-8")
    print(f"已產生 {out}：新聞 {len(data['news'])} 則、技術面 {len(data['tech'])} 則、部落格 {len(data['blogs'])} 則")


if __name__ == "__main__":
    main()
