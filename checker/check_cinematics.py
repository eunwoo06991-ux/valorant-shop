"""스킨 번들마다 VALORANT 공식 유튜브 채널의 트레일러(시네마틱) 영상을 찾아 둬요.

영상은 복사하지 않고 유튜브 영상 ID만 저장해요 (웹앱은 유튜브 플레이어로 재생).
- VALORANT 공식 채널 안에서만 검색해요 (@VALORANT/search).
- 스킨과 번들은 게임 파일 경로의 내부 코드명(예: Cyberpunk = 글리치팝 1, Cyberpunk2 = 글리치팝 2.0)으로 정확히 짝지어요.
- 이름이 같은 번들이 여러 개(1.0 / 2.0 / 3.0)면 영상 제목의 번호, 아니면 영상이 올라온 순서로 버전을 맞춰요.
  그래도 확실하지 않으면 버튼을 안 보여줘요.
결과: docs/data/cinematics.json
  {"format": 2, "bundles": {번들UUID: {"id", "title", "en", "ko", "ver"}}, "skins": {스킨UUID: 번들UUID}}
"""

import json
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote_plus

from curl_cffi import requests

OUT = Path(__file__).resolve().parent.parent / "docs" / "data" / "cinematics.json"
FORMAT = 2
PER_RUN = 120       # 한 번에 찾을 최대 수. 유튜브가 막으면 멈추고 다음 실행 때 이어서 찾아요
RECENT_DAYS = 450   # 이름 같은 번들 중 영상이 하나뿐이면, 최근 영상일 때만 '가장 최신 버전' 것으로 봐요


def norm(x: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (x or "").lower()).strip()


def bundle_code(path):
    m = re.search(r"StorefrontItem_(.+?)_DataAsset", path or "", re.I)  # Storefrontitem_ 처럼 소문자인 것도 있어요
    if not m:
        return None
    c = re.sub(r"_?(theme)?_?(mega)?_?bundle.*$", "", m.group(1).lower()).replace("_", "")
    c = re.sub(r"(mega|mini|premium)$", "", c)  # gunslinger2mega → gunslinger2 (스킨 폴더 이름과 맞춰요)
    return c or None


def skin_code(path):
    parts = (path or "").split("/")
    return parts[-2].lower().replace("_", "") if len(parts) > 2 else None


def code_version(code):
    m = re.search(r"(\d+)$", code)
    return int(m.group(1)) if m and int(m.group(1)) < 10 else 1


def walk(o):
    if isinstance(o, dict):
        if "videoRenderer" in o:
            yield o["videoRenderer"]
        for v in o.values():
            yield from walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v)


def text(node) -> str:
    if not node:
        return ""
    if "simpleText" in node:
        return node["simpleText"]
    return "".join(r.get("text", "") for r in node.get("runs", []))


def age_days(s: str) -> int:
    m = re.search(r"(\d+)\s*(y|mo|w|d|h|min|year|month|week|day|hour)", (s or "").lower())
    if not m:
        return 99999
    n, u = int(m.group(1)), m.group(2)
    return n * {"y": 365, "year": 365, "mo": 30, "month": 30, "w": 7, "week": 7, "d": 1, "day": 1}.get(u, 0)


def name_hits(title: str, name: str):
    """제목에서 번들 이름이 나오는 곳마다, 바로 뒤에 붙은 숫자(버전)를 돌려줘요. 없으면 None."""
    t, n = norm(title), norm(name)
    hits = [m.group(2) for m in re.finditer(rf"(^| ){re.escape(n)}(?: (\d+))?(?= |$)", t)]
    if not hits and " " in n:  # "Neo Frontier" ↔ "NeoFrontier"
        compact = n.replace(" ", "")
        hits = [m.group(2) for m in re.finditer(rf"(^| ){compact}(?: (\d+))?(?= |$)", t)]
    return hits


def initial_data(html: str):
    """유튜브 페이지 안의 ytInitialData(JSON)를 꺼내요. 페이지 모양이 조금씩 달라도 읽히게 했어요."""
    dec = json.JSONDecoder()
    for m in re.finditer(r'ytInitialData"?\]?\s*=\s*', html):
        rest = html[m.end():m.end() + 3_000_000].lstrip()
        try:
            if rest[:1] in "'\"":  # 문자열로 감싸진 경우
                q = rest[0]
                end = rest.index(q + ";", 1)
                raw = rest[1:end].encode().decode("unicode_escape").encode("latin-1").decode("utf-8")
                return json.loads(raw)
            if rest[:1] == "{":
                return dec.raw_decode(rest)[0]
        except Exception:  # noqa: BLE001
            continue
    raise RuntimeError("검색 결과를 읽지 못했어요")


def seconds(s: str) -> int:
    n = 0
    for part in (s or "").split(":"):
        n = n * 60 + int(part) if part.isdigit() else n
    return n


def channel_search(session, query, handle="@VALORANT"):
    r = session.get(f"https://www.youtube.com/{handle}/search?query={quote_plus(query)}&hl=en&gl=US",
                    headers={"Accept-Language": "en-US,en;q=0.9"}, cookies={"CONSENT": "YES+1"}, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    out, seen = [], set()
    for v in walk(initial_data(r.text)):
        vid = v.get("videoId")
        if vid and vid not in seen:
            seen.add(vid)
            url = v.get("navigationEndpoint", {}).get("commandMetadata", {}).get("webCommandMetadata", {}).get("url", "")
            out.append({"id": vid, "title": text(v.get("title")), "age": age_days(text(v.get("publishedTimeText"))),
                        "len": seconds(text(v.get("lengthText"))), "short": url.startswith("/shorts/")})
    return out


SKINS_PLAYLIST = "PLTFsoy_DWCOMWzK4f6ICbroM1FzHW4S7j"  # 공식 "SKINS // VALORANT" 재생목록


KR_PLAYLIST = "PL-nFmwFqKirVvuGWgYfFcC4LebYmAgH_J"  # 발로란트 한국 공식 채널 "스킨 트레일러" 재생목록


def playlist_videos(session, list_id=SKINS_PLAYLIST):
    """공식 스킨 재생목록의 영상들. 채널 검색에서 가끔 빠지는 트레일러(예: XERØFANG)도 여기서 찾아요."""
    try:
        r = session.get(f"https://www.youtube.com/playlist?list={list_id}&hl=en&gl=US",
                        headers={"Accept-Language": "en-US,en;q=0.9"}, cookies={"CONSENT": "YES+1"}, timeout=30)
        out, seen = [], set()

        def rec(o):
            if isinstance(o, dict):
                v = o.get("playlistVideoRenderer")
                if v and v.get("videoId") and v["videoId"] not in seen:
                    seen.add(v["videoId"])
                    info = text(v.get("videoInfo")).split("•")[-1]
                    out.append({"id": v["videoId"], "title": text(v.get("title")), "age": age_days(info), "pl": True,
                                "len": seconds(text(v.get("lengthText")))})
                lv = o.get("lockupViewModel")  # 유튜브가 가끔 이 새 형식으로 줘요
                if lv and lv.get("contentType") == "LOCKUP_CONTENT_TYPE_VIDEO" and lv.get("contentId") not in seen:
                    md = lv.get("metadata", {}).get("lockupMetadataViewModel", {})
                    parts = re.findall(r'"content": "([^"]*ago)"', json.dumps(md))
                    seen.add(lv["contentId"])
                    out.append({"id": lv["contentId"], "title": md.get("title", {}).get("content", ""),
                                "age": age_days(parts[0]) if parts else 99999, "pl": True,
                                "len": seconds((re.findall(r'"text": "(\d+:\d\d(?::\d\d)?)"', json.dumps(lv.get("contentImage", {}))) or [""])[0])})
                for x in o.values():
                    rec(x)
            elif isinstance(o, list):
                for x in o:
                    rec(x)
        for _ in range(3):
            rec(initial_data(r.text))
            if out:
                break
            time.sleep(5)
            r = session.get(f"https://www.youtube.com/playlist?list={list_id}&hl=en&gl=US",
                            headers={"Accept-Language": "en-US,en;q=0.9"}, cookies={"CONSENT": "YES+1"}, timeout=30)
        print(f"공식 스킨 재생목록 영상 {len(out)}개")
        return out
    except Exception as e:  # noqa: BLE001
        print("재생목록을 못 읽었어요:", e)
        return []


def has_tokens(text_norm: str, name_norm: str) -> bool:
    return bool(name_norm) and f" {name_norm} " in f" {text_norm} "


def candidates(videos, name, other_names=()):
    """트레일러 영상 중 제목에 번들 이름이 들어간 것. 각 영상에 제목 속 버전 번호(있으면)를 붙여요.
    제목에 다른 번들 이름도 들어 있으면(예: 'EVENT HORIZON : SINGULARITY' → Horizon? Singularity?) 헷갈리니 빼요."""
    out, n = [], norm(name)
    others = [o for o in other_names if o and o != n and o not in n and n not in o]
    for v in videos:
        if v.get("short"):  # 쇼츠(세로 영상)는 빼요
            continue
        t = norm(v["title"])
        trailer = any(k in t for k in ("trailer", "reveal", "cinematic"))
        # 공식 스킨 재생목록의 가로 영상은 제목에 trailer가 없어도 정식 영상으로 쳐요 (예: "Enter the Tigris")
        # 쇼츠(#해시태그), 질문, 제작 뒷이야기, 배틀패스 영상은 빼요
        if not trailer and v.get("pl") and "#" not in v["title"] and "?" not in v["title"] and not any(
                has_tokens(t, w) for w in ("how", "what", "why", "secret", "battlepass", "we", "need", "pay")):
            trailer = True
        if not trailer:  # 짧은 소개 영상(쇼츠 등)은 쓰지 않아요
            continue
        # 트레일러가 아닌 공식 짧은 소개 영상(예: "Reaver in your shop soon.")도 후보로 두되,
        # 개발 뒷이야기·패치·질문 같은 영상은 빼요
        if not trailer and (v["title"].strip().endswith("?") or any(
                has_tokens(t, w) for w in ("what", "how", "why", "patch", "demo", "tries", "tried", "behind",
                                           "didn t", "comparison", "agent", "map", "episode", "act"))):
            continue
        if any(has_tokens(t, o) for o in others):
            continue
        # 소개 영상은 스킨 이름이 고유명사로(대문자로) 나올 때만 써요 ("a storm on the horizon" 같은 문장 제외)
        first = norm(name.split()[0])
        if not trailer and not any(w.strip("[]()#.,!?…\"'")[:1].isupper() and norm(w) == first
                                   for w in v["title"].split()):
            continue
        hits = name_hits(v["title"], name)
        if hits:
            out.append({**v, "num": next((int(h) for h in hits if h), None), "kind": "trailer" if trailer else "promo"})
    return out


# 제목만으로는 자동으로 짝지을 수 없는 공식 트레일러 (영상ID, 제목, 스킨 코드명 앞부분, 한국 채널 영상ID)
FIXED_VIDEOS = [
    # 제목에 다른 번들 이름(Event Horizon)이 같이 있어서 자동으로는 빠져요. 2024년 싱귤래리티 2편(밴달·고스트·나비칼)
    ("Kwh4FtFgTCI", "EVENT HORIZON : SINGULARITY REVEAL TRAILER", "edge2", "UyagMycDjcM"),
    ("V7qg9twawZo", "VCT LOCK//IN Skin Reveal Trailer", "esportsinvitational", "lX5kIPiPETs"),
    ("z3AOg7mUP_Y", "Introducing the 2024 VCT Team Capsules // Skin Reveal Trailer", "vctcaps24", "-S4sSK83XxU"),
]

# 제목에 번호가 없어서 직접 확인한 영상 → 버전 (공개 시기·기사로 확인)
VERSION_HINTS = {
    "WLWZP6eRkiA": 2,  # RITUAL COMPLETE // Reaver Skinline Trailer (2022) → 약탈자 2.0
    "dhNyPZj-nQk": 1,  # Glitchpop! Glitchpop! Glitchpop! (2020) → 글리치팝 1편
    "WwVgA5X4lP4": 2,  # Mischief and Corruption // Oni (2023) → 도깨비 2.0
    "O3InzdUOhxs": 2,  # Ready. Set. GLOW. // RGX 11z Pro (2022) → RGX 11z Pro 2편
    "GCI_-nDNd-g": 1,  # 가이아의 복수 // 발로란트 스킨 공개 트레일러 (한국 채널, 2022) → 가이아의 복수 1편
}


def knorm(x: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]+", " ", (x or "").lower()).strip()


def kr_match(en, kr_vids, t):
    """영어 트레일러와 같은 영상을 한국 공식 채널에서 찾아요.
    쇼츠 제외, 제목에 스킨 이름(한국어나 영어)이 있고, 길이가 3초 안쪽으로 같은 영상."""
    if not en.get("len"):
        return None
    best = None
    ko, enn = knorm(t["ko"]), norm(t["en"])
    for k in kr_vids:
        if k.get("short") or not k.get("len") or abs(k["len"] - en["len"]) > 3:
            continue
        if not ((ko and f" {ko} " in f" {knorm(k['title'])} ") or has_tokens(norm(k["title"]), enn)
                or (" " in enn and enn.replace(" ", "") in norm(k["title"]).replace(" ", ""))):
            continue
        if en.get("age", 99999) < 99999 and k.get("age", 99999) < 99999 and abs(k["age"] - en["age"]) > 400:
            continue
        trailerish = any(w in k["title"] for w in ("트레일러", "공개", "Trailer", "TRAILER"))
        score = (not trailerish, abs(k["len"] - en["len"]))
        if best is None or score < best[0]:
            best = (score, k)
    return best[1] if best else None


def kr_only(t, single, kr_vids, kr_pl_ids):
    """영어 채널엔 없고 한국 채널에만 있는 정식 트레일러 (예: 가이아의 복수, 눈까 올비다도스). 쇼츠는 빼요."""
    name = knorm(t["ko"])
    for k in kr_vids:
        title = knorm(k["title"])
        if k.get("short") is not False or not name or f" {name} " not in f" {title} ":  # 쇼츠인지 확실히 아는 영상만
            continue
        if not (any(w in k["title"] for w in ("트레일러", "공개")) or k["id"] in kr_pl_ids):
            continue
        num = re.search(rf"{re.escape(name)} (\d) 0", title)
        ver = VERSION_HINTS.get(k["id"]) or (int(num.group(1)) if num else None)
        if (single and ver in (None, 1)) or (not single and ver == t["ver"]):
            return {**k, "kind": "trailer"}
    return None


def assign(group, all_cands):
    """이름이 같은 번들들(group)에 영상을 짝지어요. 돌려주는 값: {번들UUID: 영상}
    공식 트레일러만 써요. 몇 편 영상인지 확실할 때만 그 버전에 붙여요."""
    cands = [c for c in all_cands if c["kind"] == "trailer"]
    if len(group) == 1:
        plain = [c for c in cands if c["num"] is None or c["num"] > 9]  # '2.0' 같은 번호 붙은 건 다른 번들
        return {group[0]["uuid"]: plain[0]} if plain else {}
    res, used = {}, set()
    by_ver = {t["ver"]: t for t in group}
    for c in cands:  # 제목만으로는 몇 편인지 알 수 없는 영상은 직접 확인한 버전으로 (VERSION_HINTS)
        v = VERSION_HINTS.get(c["id"])
        if v in by_ver and by_ver[v]["uuid"] not in res:
            res[by_ver[v]["uuid"]] = c
            used.add(c["id"])
    for c in cands:  # 제목에 번호가 있으면 그 버전 (예: "Prime 2.0")
        if c["num"] in by_ver and by_ver[c["num"]]["uuid"] not in res:
            res[by_ver[c["num"]]["uuid"]] = c
            used.add(c["id"])
    left_v = sorted(v for v, t in by_ver.items() if t["uuid"] not in res)
    left_c = sorted([c for c in cands if c["id"] not in used and c["num"] is None], key=lambda c: -c["age"])
    if left_v and len(left_c) == len(left_v):  # 영상 수 = 버전 수 → 오래된 영상부터 1편, 2편…
        for v, c in zip(left_v, left_c):
            res[by_ver[v]["uuid"]] = c
    elif len(left_c) == 1 and left_v and left_v[-1] == max(by_ver) and left_c[0]["age"] < RECENT_DAYS:
        res[by_ver[left_v[-1]]["uuid"]] = left_c[0]  # 최근 영상 하나뿐 → 가장 최신 버전
    # 확실하지 않은 버전에는 버튼을 띄우지 않아요 (다른 버전 영상을 돌려 쓰지 않음)
    return res


def main():
    session = requests.Session(impersonate="chrome")

    def get(p):
        return session.get(f"https://valorant-api.com/v1/{p}", timeout=60).json()["data"]

    ko = {b["uuid"]: b["displayName"] for b in get("bundles?language=ko-KR")}
    skins_by_code = defaultdict(list)
    all_skins = get("weapons/skins")
    for s in all_skins:
        c = skin_code(s.get("assetPath"))
        if c:
            skins_by_code[c].append(s["uuid"].lower())

    groups = defaultdict(list)
    bundles = get("bundles")
    name_count = defaultdict(int)
    for b in bundles:
        name_count[norm(b.get("displayName"))] += 1
    all_names = {norm(b.get("displayName")) for b in bundles if b.get("displayName")}
    for b in bundles:
        c, name = bundle_code(b.get("assetPath")), (b.get("displayName") or "").strip()
        n = norm(name)
        if name and (not c or c not in skins_by_code) and name_count[n] == 1 and len(n) >= 3:
            # 코드명으로 못 찾는 번들(예: CYRAX, 챔피언스 2021)은 '번들이름 + 총이름' 스킨으로 짝지어요.
            # 이름이 겹치는 번들은 헷갈리니까 이 방법을 안 써요.
            mine = [sk["uuid"].lower() for sk in all_skins if norm(sk.get("displayName")).startswith(n + " ")
                    and not any(o != n and o.startswith(n + " ") and norm(sk.get("displayName")).startswith(o + " ")
                                for o in all_names)]
            if mine:
                c = "name:" + n
                skins_by_code[c] = mine
        # 스킨이 실제로 들어 있는 번들만 (VCT 팀 캡슐 등은 트레일러가 없어서 제외)
        if c and name and c in skins_by_code and not name.upper().startswith("VCT"):
            groups[norm(name)].append({"uuid": b["uuid"], "code": c, "en": name, "ko": ko.get(b["uuid"], name),
                                       "ver": code_version(c)})

    prev = json.loads(OUT.read_text("utf-8")) if OUT.exists() else {}
    ok_prev = prev.get("format") == FORMAT
    prev_found = prev.get("bundles", {}) if ok_prev else {}
    checked = prev.get("checked", {}) if ok_prev else {}
    found, fails, stopped, done = {}, 0, False, 0
    for key, group in groups.items():  # 지난번 결과를 먼저 깔아 두고, 새로 찾은 번들만 바꿔요
        for t in group:
            if t["uuid"] in prev_found:
                found[t["uuid"]] = {**prev_found[t["uuid"]], "code": t["code"]}

    def save(final=False):
        clean = {k: dict(v) for k, v in found.items()}
        uses = defaultdict(list)
        for uid, v in clean.items():
            uses[v["id"]].append(uid)
        for ids in uses.values():  # 같은 영상이 이름이 다른 번들 두 개 이상에 걸리면 확실하지 않으니 모두 빼요
            if len({norm(clean[i]["en"]) for i in ids}) > 1:
                if final:
                    print("· 같은 영상이 여러 번들에 걸려서 뺌:", ", ".join(clean[i]["en"] for i in ids))
                for i in ids:
                    clean.pop(i, None)
        skin_map = {sk: uid for uid, v in clean.items() for sk in skins_by_code[v.pop("code")]}
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps({"format": FORMAT, "updated_at": datetime.now(timezone.utc).isoformat(),
                                   "bundles": clean, "skins": skin_map, "checked": checked,
                                   "progress": f"{sum(1 for k in groups if k in checked)}/{len(groups)}"},
                                  ensure_ascii=False, sort_keys=True), "utf-8")
        if final:
            print(f"트레일러 찾은 번들 {len(clean)}개 · 버튼 생기는 스킨 {len(skin_map)}개")
    # 아직 한 번도 안 찾은 번들 → 가장 오래전에 찾은 번들 순서로 (막혀도 다음번엔 이어서 찾아요)
    # 예전 파일에 찾은 기록(checked)이 없으면, 지난번에 찾은 번들 이름(가나다…ABC 순) 까지는 이미 찾아본 걸로 쳐요
    cutoff = max((norm(v["en"]) for v in prev_found.values()), default="") if not checked else ""
    order = sorted(groups.items(), key=lambda kv: (
        checked.get(kv[0]) or ("1" if cutoff and kv[0] <= cutoff else ""), kv[0]))
    pl_vids = playlist_videos(session)
    kr_pl = [{**v, "pl": True, "short": None} for v in playlist_videos(session, KR_PLAYLIST)]
    kr_pl_ids = {v["id"] for v in kr_pl}
    print(f"번들 이름 {len(groups)}개 중 이번에 최대 {PER_RUN}개를 공식 채널에서 찾아요")
    for key, group in order:
        if done >= PER_RUN:
            stopped = True
        if stopped:  # 이번에 못 찾은 번들은 지난번 결과를 그대로 둬요
            continue
        if len(group) > 1 and len({t["ver"] for t in group}) != len(group):
            print("· 구분 불가, 건너뜀:", group[0]["en"])
            continue
        try:
            vids, ok = [], False
            for wait in (0, 15, 45):  # 막히면 새 연결로 잠깐 쉬었다가 다시 시도해요
                time.sleep(wait)
                if wait:
                    session = requests.Session(impersonate="chrome")
                try:
                    vids = channel_search(session, group[0]["en"])
                    pl_ids = {p["id"] for p in pl_vids}
                    vids = [{**v, "pl": v["id"] in pl_ids} for v in vids]
                    vids += [p for p in pl_vids if p["id"] not in {v["id"] for v in vids}]
                    # 결과가 비면, 정말 영상이 없는 건지 확실히 있는 검색어로 확인해요
                    ok = bool(vids) or bool(channel_search(session, "Skin Reveal Trailer"))
                except RuntimeError as e:
                    print("  다시 시도:", e)
                if ok:
                    break
            if not ok:
                raise RuntimeError("유튜브가 잠깐 막은 듯")
            fails = 0
            done += 1
            checked[key] = datetime.now(timezone.utc).isoformat()
        except Exception as e:  # noqa: BLE001
            print("✗", group[0]["en"], e)
            fails += 1
            if fails >= 4:
                print("유튜브가 계속 막아서 나머지는 지난번 결과를 쓰고, 다음 실행 때 이어서 찾을게요")
                stopped = True
            continue
        got = assign(group, candidates(vids, group[0]["en"], all_names))
        kr_vids = []
        try:  # 한국 공식 채널에 같은 트레일러가 있으면 그 영상을 먼저 써요 (한국어 이름 → 영어 이름 순서로 검색)
            for q in dict.fromkeys([group[0]["ko"], group[0]["en"]]):
                time.sleep(2)
                kr_vids += channel_search(session, q, "@VALORANTkr")
        except Exception as e:  # noqa: BLE001
            print("  한국 채널 검색 실패:", e)
        seen_kr = {k["id"] for k in kr_vids}
        kr_vids += [p for p in kr_pl if p["id"] not in seen_kr]  # 한국 스킨 트레일러 재생목록도 같이 봐요
        for t in group:
            found.pop(t["uuid"], None)
            c = got.get(t["uuid"])
            if c:
                k = kr_match(c, kr_vids, t)
                c = {**c, "id_en": c["id"], "id": k["id"], "lang": "ko"} if k else {**c, "id_en": c["id"], "lang": "en"}
            else:
                k = kr_only(t, len(group) == 1, kr_vids, kr_pl_ids)
                if k:
                    c = {**k, "id_en": None, "lang": "ko"}
            label = t["en"] + (f" v{t['ver']}" if len(group) > 1 else "")
            print(("✓ " if c else "· ") + label, ("→ " + c["title"]) if c else "")
            if c:
                found[t["uuid"]] = {"id": c["id"], "id_en": c.get("id_en"), "lang": c.get("lang", "en"), "title": c["title"], "en": t["en"], "ko": t["ko"],
                                    "ver": t["ver"] if len(group) > 1 else None, "code": t["code"],
                                    "family": bool(c.get("family")), "kind": c.get("kind", "trailer"),
                                    "year": (datetime.now(timezone.utc) - timedelta(days=c["age"])).year
                                    if c.get("age", 99999) < 99999 else None}
        if done % 5 == 0:
            save()  # 중간에 끊겨도 여기까지 찾은 건 남게 자주 저장해요
        time.sleep(4)

    # 자동으로 못 찾는 공식 트레일러를 정해진 스킨에 붙여요
    code_bundle = {}
    for b in bundles:
        c = bundle_code(b.get("assetPath"))
        if c:
            code_bundle.setdefault(c, b)
    for en_id, title, prefix, kr_id in FIXED_VIDEOS:
        vid = kr_id or en_id
        mine = sorted({sk for c, lst in skins_by_code.items() if c.startswith(prefix) for sk in lst})
        b = code_bundle.get(prefix) or next((x for c, x in code_bundle.items() if c.startswith(prefix)), None)
        if not mine or not b:
            continue
        for uid in [u for u, v in found.items() if v["code"] == prefix]:
            found.pop(uid)
        skins_by_code["fixed:" + prefix] = mine
        name = b.get("displayName") or prefix
        found[b["uuid"]] = {"id": vid, "id_en": en_id, "lang": "ko" if kr_id else "en", "title": title, "en": name, "ko": ko.get(b["uuid"], name),
                            "ver": code_version(prefix) if prefix[-1].isdigit() and prefix != "vctcaps24" else None,
                            "code": "fixed:" + prefix, "family": False, "kind": "trailer", "year": None}

    save(final=True)

if __name__ == "__main__":
    main()
