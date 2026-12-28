"""발로란트 공식 패치노트에서 바뀐 점만 짧게 뽑아 둬요. 로그인은 필요 없어요.

- 바뀐 점 목록만 담아요. 개발자 설명글과 그림은 복사하지 않고 공식 글로 연결해요.
- 앱에서는 항목마다 앞의 몇 줄(show)만 보이고, 누르면 나머지가 펼쳐져요.
- 공식 글에 영상이 있으면 영상 주소만 담아요 (앱에서 유튜브 플레이어로 재생해요).
- 발로란트 공식 유튜브(한국 채널 먼저, 없으면 영어 채널)에서 제목에 그 패치 번호가 있는 영상도 찾아요. 쇼츠는 빼요.
- 이미 담아 둔 패치는 다시 읽지 않아요. 가장 최신 패치만 나중에 고쳐질 수 있어서 매번 확인해요.
결과: docs/data/patchnotes.json
"""

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

OUT = Path(__file__).resolve().parent.parent / "docs" / "data" / "patchnotes.json"
SITE = "https://playvalorant.com"
LIST = SITE + "/ko-kr/news/tags/patch-notes/"
KEEP = 12        # 보여줄 패치 수
MAX_ITEMS = 6    # 펼치기 전에 보여줄 줄 수
MAX_BUGS = 3     # 버그 수정은 더 짧게
MAX_LEN = 90     # 소개글과 영상 제목 길이
MAX_ITEM_LEN = 400
KST = timezone(timedelta(hours=9))


def clean(s):
    return re.sub(r"\s+", " ", (s or "").replace(">>>", "→")).strip()


def short(s, limit=MAX_LEN):
    s = clean(s)
    return s if len(s) <= limit else s[:limit - 1].rstrip() + "…"


class Article(HTMLParser):
    """제목(h1~h4), 문단, 목록을 나온 순서대로 모아요. 목록 안의 목록은 '윗줄: 아랫줄' 로 이어요."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.meta, self.time = [], {}, ""
        self.skip, self.head, self.para, self.li = 0, None, None, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            self.meta[a.get("property") or a.get("name") or ""] = a.get("content") or ""
        elif tag == "time" and not self.time:
            self.time = a.get("datetime") or ""
        if tag in ("iframe", "video", "source", "a") and not self.skip:
            url = a.get("src") or a.get("href") or ""
            yt = re.search(r"(?:youtube(?:-nocookie)?\.com/(?:embed/|watch\?(?:.*&)?v=)|youtu\.be/)([\w-]{11})(?![\w-])", url)
            if yt:
                self.out.append(("video", {"yt": yt.group(1)}))
            elif tag != "a" and re.match(r"https://[^?]+\.(mp4|webm)(\?|$)", url):
                self.out.append(("video", {"src": url}))
        if tag in ("script", "style", "nav", "header", "footer", "noscript", "svg"):
            self.skip += 1
        elif self.skip:
            return
        elif tag in ("h1", "h2", "h3", "h4"):
            self.head = [tag, ""]
        elif tag == "li":
            if self.li:
                self.li[-1]["kids"] = True
            self.li.append({"text": "", "kids": False})
        elif tag == "p" and not self.li:
            self.para = ""
        elif tag == "br":
            self.handle_data(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav", "header", "footer", "noscript", "svg"):
            self.skip = max(0, self.skip - 1)
        elif self.skip:
            return
        elif self.head and tag == self.head[0]:
            self.out.append((tag, clean(self.head[1])))
            self.head = None
        elif tag == "li" and self.li:
            me = self.li.pop()
            t = clean(me["text"])
            if t and not me["kids"]:
                up = [clean(x["text"]).rstrip(":：. ") for x in self.li if clean(x["text"])]
                self.out.append(("li", f"{up[-1]}: {t}" if up and len(up[-1]) <= 30 else t))
        elif tag == "p" and self.para is not None:
            if clean(self.para):
                self.out.append(("p", clean(self.para)))
            self.para = None

    def handle_data(self, data):
        if self.skip:
            return
        if self.head:
            self.head[1] += data
        elif self.li:
            self.li[-1]["text"] += data
        elif self.para is not None:
            self.para += data


def parse(html):
    a = Article()
    a.feed(html)
    a.close()
    scope, cur, sections, seen = "", None, [], []
    for tag, text in a.out:
        if tag == "video":
            if text not in seen:
                seen.append(text)
                if cur is None:
                    cur = {"name": "영상", "scope": scope, "li": [], "p": [], "videos": []}
                    sections.append(cur)
                cur["videos"].append(text)
            continue
        if tag in ("h1", "h2") and re.search(r"관련 (글|기사|콘텐츠)", text):
            break  # 여기부터는 다른 글 목록이에요
        if tag in ("h1", "h2", "h3"):
            if re.fullmatch(r"(전체|모든) 플랫폼|(PC|콘솔) (한정|전용)", text):
                scope, cur = "" if "플랫폼" in text else text.split()[0], None
            elif tag == "h2" or (tag == "h3" and cur is None):
                cur = {"name": text, "scope": scope, "li": [], "p": [], "videos": []}
                sections.append(cur)
        elif cur is not None and tag in ("li", "p"):
            cur[tag].append(text)
    out = []
    for s in sections:
        # 링크만 있는 줄과 '워든' 같은 소제목만 있는 줄은 빼요
        items = [x for x in s["li"] or s["p"] if not x.startswith("http") and (len(x) > 6 or re.search(r"\d", x))]
        if not s["name"] or not (items or s["videos"]):
            continue
        n = MAX_BUGS if "버그" in s["name"] else MAX_ITEMS
        out.append({"name": s["name"], "scope": s["scope"], "show": n, "items": [short(x, MAX_ITEM_LEN) for x in items]}
                   | ({"videos": s["videos"]} if s["videos"] else {}))
    return a, out


def version(url):
    m = re.search(r"patch-notes-(\d{1,2})[-.]?(\d{2})/?$", url)
    return f"{int(m.group(1))}.{m.group(2)}" if m else None


def order(p):
    return tuple(int(x) for x in p["ver"].split("."))


def day(a, html):
    """올라온 날짜 (한국 시간)."""
    t = a.time or a.meta.get("article:published_time") or ""
    if not t:
        m = re.search(r'"(?:publishDate|publishedAt|datePublished|date)"\s*:\s*"(\d{4}-\d\d-\d\d[^"]*)"', html)
        t = m.group(1) if m else ""
    try:
        d = datetime.fromisoformat(t.replace("Z", "+00:00"))
        return (d.astimezone(KST) if d.tzinfo else d).date().isoformat()
    except ValueError:
        return t[:10]


def get(url):
    with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def renderers(o):
    if isinstance(o, dict):
        if "videoRenderer" in o:
            yield o["videoRenderer"]
        for v in o.values():
            yield from renderers(v)
    elif isinstance(o, list):
        for v in o:
            yield from renderers(v)


def tidy(title, v):
    """'… 등 v13.10패치노트 하이라이트 - 발로란트' → '…', '제목 // v13.04패치 - 발로란트' → '제목'"""
    t = re.sub(r"\s*-\s*(발로란트|VALORANT)\s*$", "", clean(title))
    t = re.sub(r"\s*(//)?\s*v" + re.escape(v) + r"\s*(패치노트 하이라이트|패치)\s*(//.*)?$", "", t)
    return short(t) or clean(title)


def search_videos(channel, query, v):
    url = f"https://www.youtube.com/@{channel}/search?query={quote(query)}"
    with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "ko"}), timeout=30) as r:
        html = r.read().decode("utf-8", "replace")
    m = re.search(r"var ytInitialData = (.*?);</script>", html, re.S)
    if not m:
        raise ValueError("유튜브 검색 결과를 읽지 못했어요")
    out = []
    for x in renderers(json.loads(m.group(1))):
        title = "".join(r.get("text", "") for r in x.get("title", {}).get("runs", []))
        if not re.search(r"(?<![\d.])" + re.escape(v) + r"(?!\d)", title) or not re.search("패치|patch", title, re.I):
            continue
        link = x.get("navigationEndpoint", {}).get("commandMetadata", {}).get("webCommandMetadata", {}).get("url", "")
        if "/shorts/" in link:
            continue
        out.append({"yt": x["videoId"], "title": tidy(title, v), "len": x.get("lengthText", {}).get("simpleText", ""), "main": "하이라이트" in title})
    return out


def add_videos(p):
    """패치 하나의 유튜브 영상. 이미 찾은 건 그대로 두고 새 영상만 더해요."""
    v, old = p["ver"], p.get("videos", [])
    found = search_videos("VALORANTkr", f"v{v} 패치", v)
    if not found and not old:
        found = search_videos("VALORANT", f"Patch {v}", v)
    seen = {x["yt"] for x in old} | {x.get("yt") for s in p["sections"] for x in s.get("videos", [])}
    new = {x["yt"]: x for x in found if x["yt"] not in seen}
    p["videos"] = sorted(old + list(new.values()), key=lambda x: not x["main"])


def find_links(html):
    found = {}
    for path in re.findall(r"/ko-kr/news/game-updates/valorant-patch-notes-[0-9.-]+", html, re.I):
        path = path.rstrip("-.").lower()
        v = version(path)
        if v:
            found.setdefault(v, SITE + path + "/")
    return found


def main():
    prev = json.loads(OUT.read_text("utf-8")) if OUT.exists() else {}
    have = {p["ver"]: p for p in prev.get("patches", [])}
    links = find_links(get(LIST))
    if not links:
        sys.exit("패치노트 목록을 찾지 못했어요. 사이트 모양이 바뀐 것 같아요.")
    newest = list(links)[:KEEP]  # 목록은 최신 글부터 나와요 (번호로 고르면 만우절 '20.04 패치' 가 끼어들어요)
    failed = 0
    for v in newest:
        done = have.get(v, {}).get("sections")
        if v != newest[0] and done and all("show" in s for s in done):  # show 가 없으면 줄여서 담던 예전 자료라 다시 읽어요
            continue
        try:
            html = get(links[v])
            a, sections = parse(html)
            if not sections:
                raise ValueError("바뀐 점을 찾지 못했어요")
            old = have.get(v, {})
            have[v] = {"ver": v, "date": old.get("date") or day(a, html),
                       "desc": old.get("desc") or short(a.meta.get("og:description") or a.meta.get("description")),
                       "url": links[v], "sections": sections} | ({"videos": old["videos"]} if "videos" in old else {})
            print("확인:", v, len(sections), "항목")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print("실패:", v, e)
            have.setdefault(v, {"ver": v, "date": "", "desc": "", "url": links[v], "sections": []})  # 링크라도 보여줘요. 다음에 다시 읽어요
    patches = sorted(have.values(), key=order, reverse=True)[:KEEP]
    for i, p in enumerate(patches):
        if any(x.get("short") for x in p.get("videos", [])):
            p["videos"] = [x for x in p["videos"] if not x.get("short")]
        if "videos" in p and i > 1:
            continue  # 영상은 패치 며칠 뒤에도 올라와서 최신 2개는 매번 다시 찾아요
        try:
            add_videos(p)
        except Exception as e:  # noqa: BLE001
            print("영상 찾기 실패:", p["ver"], e)  # 다음 실행 때 다시 찾아요
    if patches != prev.get("patches"):
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps({"format": 1, "updated_at": datetime.now(timezone.utc).isoformat(), "patches": patches},
                                  ensure_ascii=False, indent=1), "utf-8")
    print(f"패치 {len(patches)}개 · 유튜브 영상 {sum(len(p.get('videos', [])) for p in patches)}개 · 실패 {failed}개")


if __name__ == "__main__":
    main()
