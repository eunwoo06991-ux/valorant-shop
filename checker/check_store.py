"""발로란트 일일 상점 확인 + 디스코드 알림.

GitHub Actions 에서 매시간 실행됩니다. 필요한 환경 변수(= GitHub Secrets):
  RIOT_COOKIES         라이엇 로그인 쿠키 (Cookie-Editor JSON 내보내기 또는 "ssid=...; clid=..." 형식)
  RIOT_COOKIES_2 ~ _5  (선택) 더 등록한 계정의 쿠키
  DISCORD_WEBHOOK_URL  디스코드 웹훅 주소
  ACCOUNT              (선택) 이 번호의 계정만 확인. 비우면 등록된 계정 모두
  REQ                  (선택) 웹앱이 결과를 알아보려고 넣는 요청 번호
  HOURLY               (선택) 매시간 확인이면 1. 실패해도 GitHub 실패 메일이 매시간 오지 않게 해요
결과: 계정 1 은 docs/data/, 계정 2~5 는 docs/data/accounts/<번호>/ 의 store.json, owned.json
      docs/data/accounts.json 에는 등록된 계정 번호만 적어요 (이름과 쿠키는 저장하지 않아요)
"""

import base64
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from curl_cffi import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
COOKIE_CACHE = ROOT / ".cache" / "cookies.bin"
KST = timezone(timedelta(hours=9))
MAX_ACCOUNTS = 5

AUTH_URL = (
    "https://auth.riotgames.com/authorize?redirect_uri=https%3A%2F%2Fplayvalorant.com%2Fopt_in"
    "&client_id=play-valorant-web-prod&response_type=token%20id_token&nonce=1&scope=account%20openid"
)
CLIENT_PLATFORM = base64.b64encode(json.dumps({
    "platformType": "PC",
    "platformOS": "Windows",
    "platformOSVersion": "10.0.19042.1.256.64bit",
    "platformChipset": "Unknown",
}).encode()).decode()
VP = "85ad13f7-3d1b-5128-9eb2-7cd8ee0b5741"
RP = "e59aa87c-4cbf-517a-5983-6e81511be9b7"
KC = "85ca954a-41f2-ce94-9b45-8ca3dd39a00d"  # 킹덤 크레딧
SKIN_LEVEL_TYPE = "e7c63390-eda7-46e0-bb7a-a6abdacd2433"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


# 처음부터 쓰던 계정 (라이엇 식별 번호의 지문). 아래 지난 상점은 이 계정의 기록이라 다른 계정에는 넣지 않아요
FIRST_ACCOUNT = "c1e88587a467c501"

# 달력 기록을 시작할 때 채워 넣는 지난 상점 (저장소 커밋 기록에서 확인한 날짜만)
PAST_STORES = {
    "2026-12-21": ["c97cd8a3-44ef-8425-5bf6-11bf72128606", "e902ec2b-4491-c455-ab88-3799dd7c8f93",
                   "edb386a1-4d02-4fd0-2f84-f8bf6434e5c4", "6460edbf-458d-bf61-7519-519305ba5da2"],
    "2026-12-22": ["f91a1dd8-4f5f-bce4-f01d-4da95322c485", "9ad4308f-4ffb-03a8-25c3-7a80b60579de",
                   "52a1647c-42d9-b40e-16cf-a7821566ad81", "f0ba8044-4964-ba1f-7f0f-e68dc2118d42"],
    "2026-12-23": ["4f6033d5-4b24-94f0-31ab-f6969a2c926c", "d8d5d7a1-4d81-8560-54bc-0692ab40f69b",
                   "8504529f-4555-64a6-6f18-28a4438336e1", "1ecb1abc-41a4-f789-39a5-4583f043d688"],
    "2026-12-24": ["e06fd704-4171-b5ea-5028-d3befb62107d", "685af060-4934-e262-543d-5d96ed42257d",
                   "4c926aa9-4f26-bc80-c486-9b888333373f", "1cb0bdf7-46e1-92d5-b400-988c99f25d81"],
}


class AuthExpired(Exception):
    pass


# ---------------------------------------------------------------- 쿠키 관리

def parse_cookies(raw: str) -> dict:
    raw = (raw or "").strip()
    if not raw:
        return {}
    if raw[0] in "[{":
        data = json.loads(raw)
        if isinstance(data, dict):
            return {k: str(v) for k, v in data.items()}
        return {c["name"]: c["value"] for c in data if "name" in c and "value" in c}
    out = {}
    for part in raw.replace("\n", ";").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _fernet() -> Fernet:
    # 웹훅 주소(비밀값)에서 암호화 키를 만듭니다. 캐시에 남는 쿠키가 평문으로 노출되지 않게 하기 위함.
    secret = os.environ.get("COOKIE_ENCRYPTION_KEY") or os.environ.get("DISCORD_WEBHOOK_URL", "")
    key = hashlib.sha256(("valshop:" + secret).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def cookie_file(slot: int) -> Path:
    return COOKIE_CACHE if slot == 1 else COOKIE_CACHE.with_name(f"cookies-{slot}.bin")


def load_cached_cookies(slot: int = 1):
    """(쿠키, 그때 쓰던 비밀값의 지문). 예전 형식 파일이면 지문이 None 이에요."""
    try:
        data = json.loads(_fernet().decrypt(cookie_file(slot).read_bytes()))
    except (OSError, InvalidToken, ValueError):
        return {}, None
    return (data["cookies"], data.get("secret")) if isinstance(data.get("cookies"), dict) else (data, None)


def save_cached_cookies(cookies: dict, slot: int, secret: str) -> None:
    f = cookie_file(slot)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(_fernet().encrypt(json.dumps({"cookies": cookies, "secret": fingerprint(secret)}).encode()))


# ---------------------------------------------------------------- 계정

def fingerprint(text: str) -> str:
    return hashlib.sha256(("valshop:" + text).encode()).hexdigest()[:16]


def secret_of(slot: int) -> str:
    """계정 1 은 RIOT_COOKIES, 계정 2~5 는 RIOT_COOKIES_2 ~ RIOT_COOKIES_5 비밀값을 써요."""
    return os.environ.get("RIOT_COOKIES" if slot == 1 else f"RIOT_COOKIES_{slot}", "").strip()


def picked_slot() -> int:
    """웹앱에서 고른 계정 번호 (비어 있으면 0)."""
    raw = os.environ.get("ACCOUNT", "").strip()
    if not raw:
        return 0
    if raw not in [str(n) for n in range(1, MAX_ACCOUNTS + 1)]:
        raise SystemExit("계정 번호가 올바르지 않아요")
    return int(raw)


def account_dir(slot: int) -> Path:
    return DATA if slot == 1 else DATA / "accounts" / str(slot)


def login(session, slot: int):
    """그 계정으로 로그인. 실패하면 None.

    보통은 지난번에 갱신해 둔 쿠키를 먼저 써요. 비밀값이 바뀌었으면 다른 계정일 수 있어서
    예전 쿠키는 쓰지 않아요 (지문이 없는 예전 형식 파일은 새 비밀값이 안 될 때만 써요).
    """
    raw = secret_of(slot)
    try:
        from_secret = parse_cookies(raw)
    except (ValueError, TypeError, AttributeError):
        print(f"계정 {slot}: 비밀값을 읽을 수 없어요 (쿠키를 끝까지 복사했는지 확인해 주세요)")
        from_secret = {}
    cached, mark = load_cached_cookies(slot)
    if mark is None:
        order = [("secret", from_secret), ("cache", cached)]
    elif not raw or mark == fingerprint(raw):
        order = [("cache", cached), ("secret", from_secret)]
    else:
        order = [("secret", from_secret)]
    for name, cookies in order:
        if not cookies:
            continue
        try:
            result = riot_login(session, cookies)
        except AuthExpired as e:
            print(f"계정 {slot}: {name} 쿠키로 로그인 실패: {e}")
            continue
        save_cached_cookies(result[4], slot, raw)
        print(f"계정 {slot}: 로그인 성공 ({name} 쿠키)")
        return result[:4]
    return None


# ---------------------------------------------------------------- 라이엇 인증

def reauth(session: requests.Session, cookies: dict):
    """쿠키로 access_token/id_token 을 받고, 갱신된 쿠키를 돌려줍니다."""
    session.cookies.clear()
    for k, v in cookies.items():
        session.cookies.set(k, v, domain="auth.riotgames.com")
    r = session.get(AUTH_URL, allow_redirects=False, timeout=30)
    loc = r.headers.get("location", "")
    if "access_token=" not in loc:
        raise AuthExpired(f"재인증 실패 (HTTP {r.status_code})")
    frag = dict(p.split("=", 1) for p in loc.split("#", 1)[1].split("&") if "=" in p)
    new_cookies = dict(cookies)
    for c in session.cookies.jar:
        if "riotgames.com" in (c.domain or "") and c.value:
            new_cookies[c.name] = c.value
    return frag["access_token"], frag.get("id_token", ""), new_cookies


def get_json(session, method, url, **kw):
    r = session.request(method, url, timeout=30, **kw)
    if r.status_code >= 400:
        raise RuntimeError(f"{method} {url} -> HTTP {r.status_code}: {r.text[:300]}")
    return r.json()


def riot_login(session, cookies: dict):
    access, id_token, new_cookies = reauth(session, cookies)
    auth = {"Authorization": f"Bearer {access}"}
    ent = get_json(session, "POST", "https://entitlements.auth.riotgames.com/api/token/v1",
                   headers=auth, json={})["entitlements_token"]
    puuid = get_json(session, "GET", "https://auth.riotgames.com/userinfo", headers=auth)["sub"]
    region = "kr"
    try:
        geo = get_json(session, "PUT", "https://riot-geo.pas.si.riotgames.com/pas/v1/product/valorant",
                       headers=auth, json={"id_token": id_token})
        region = geo["affinities"]["live"]
    except Exception as e:  # noqa: BLE001
        print("지역 조회 실패, kr 로 진행:", e)
    shard = {"latam": "na", "br": "na"}.get(region, region)
    return access, ent, puuid, shard, new_cookies


# ---------------------------------------------------------------- 스킨 정보

def load_catalog(session):
    skins = get_json(session, "GET", "https://valorant-api.com/v1/weapons/skins?language=ko-KR")["data"]
    tiers = get_json(session, "GET", "https://valorant-api.com/v1/contenttiers?language=ko-KR")["data"]
    tier_map = {t["uuid"]: {"name": t["devName"], "color": "#" + (t.get("highlightColor") or "ffffffff")[:6],
                            "icon": t.get("displayIcon")} for t in tiers}
    by_level = {}
    for s in skins:
        tier = tier_map.get(s.get("contentTierUuid") or "", {})
        for i, lvl in enumerate(s.get("levels") or []):
            by_level[lvl["uuid"].lower()] = {
                "skin": s["uuid"].lower(),
                "name": s["displayName"],
                "icon": (lvl.get("displayIcon") or s.get("displayIcon")
                         or ((s.get("chromas") or [{}])[0].get("fullRender"))),
                "tier": tier.get("name"),
                "tier_color": tier.get("color"),
                "base_level": i == 0,
            }
    return by_level


def describe(level_uuid, by_level, price=None, **extra):
    info = by_level.get(level_uuid.lower(), {"skin": level_uuid.lower(), "name": "알 수 없는 스킨", "icon": None})
    return {"level": level_uuid.lower(), "skin": info["skin"], "name": info["name"], "icon": info.get("icon"),
            "tier": info.get("tier"), "tier_color": info.get("tier_color"), "price": price, **extra}


def is_wished(item, wishlist):
    for w in wishlist:
        w = str(w).strip().lower()
        if not w:
            continue
        if UUID_RE.match(w):
            if w in (item["skin"], item["level"]):
                return True
        elif w in item["name"].lower():
            return True
    return False


# ---------------------------------------------------------------- 디스코드

def discord(payload):
    url = os.environ.get("DISCORD_WEBHOOK_URL")
    if not url:
        print("DISCORD_WEBHOOK_URL 이 없어서 알림을 건너뜁니다.")
        return
    r = requests.post(url, json=payload, timeout=30)
    print("디스코드 응답:", r.status_code)


def embed(item, color=0xFF4655, night=False):
    desc = f"💰 {item['price']:,} VP" if item.get("price") else ""
    if night:
        desc = f"🌙 야시장 {item['discount']}% 할인 · {item['price']:,} VP (원가 {item['base_price']:,})"
    e = {"title": item["name"], "description": desc, "color": color}
    if item.get("icon"):
        e["thumbnail"] = {"url": item["icon"]}
    return e


# ---------------------------------------------------------------- 상점 기록 (달력)

def store_day(ends_iso: str) -> str:
    """상점이 열린 날짜(한국 시간). 끝나는 시각의 하루 전이며, 몇 초 어긋나는 것은 분 단위로 맞춰요."""
    opened = datetime.fromisoformat(ends_iso) - timedelta(days=1) + timedelta(seconds=30)
    return opened.astimezone(KST).date().isoformat()


def update_history(prev: dict, daily: list, daily_ends: str, account: str):
    """날짜 → 그날 오늘의 상점에 나온 스킨 목록. 예전 기록은 지우지 않고 계속 쌓아요.

    같은 번호에 다른 계정을 넣으면 달력이 섞이지 않게, 앞 계정 기록은 others 에 따로 보관해요.
    """
    others = dict(prev.get("other_history") or {})
    same = account_of(prev) == account
    if same:
        history = dict(prev.get("history") or {})
    else:
        old, _ = update_history({**prev, "other_history": {}}, [], "", account_of(prev)) if prev else ({}, {})
        if old:
            others[account_of(prev)] = old
        history = others.pop(account, {})
    if account == FIRST_ACCOUNT:
        history = {**PAST_STORES, **history}
    for items, ends in ((prev.get("daily") if same else None, prev.get("daily_ends")), (daily, daily_ends)):
        if items and ends:
            history[store_day(ends)] = [it["skin"] for it in items]
    return dict(sorted(history.items())), others


def account_of(store: dict) -> str:
    # 계정 표시가 없는데 상점 기록은 있으면, 계정 기능을 넣기 전에 쓰던 첫 계정의 것이에요
    return store.get("account") or (FIRST_ACCOUNT if store.get("daily") else "")


# ---------------------------------------------------------------- 메인

def check(slot: int, many: bool) -> str:
    """계정 하나의 상점을 확인해요. 결과: ok / expired(로그인 실패) / same(앞 번호와 같은 계정)"""
    out_dir = account_dir(slot)
    store_file = out_dir / "store.json"
    wl_file = DATA / "wishlist.json"
    settings = json.loads(wl_file.read_text("utf-8")) if wl_file.exists() else {}
    # 찜은 계정마다 따로예요. 계정 1 은 wishlist.json, 계정 2~5 는 accounts/<번호>/wishlist.json (없으면 찜 없음)
    # "매일 요약 받기" 설정은 모든 계정이 wishlist.json 것을 같이 써요
    own_file = out_dir / "wishlist.json"
    own = settings if slot == 1 else json.loads(own_file.read_text("utf-8")) if own_file.exists() else {}
    wishlist = own.get("skins", [])
    prev = json.loads(store_file.read_text("utf-8")) if store_file.exists() else {}
    session = requests.Session(impersonate="chrome")

    # 1) 로그인
    logged = login(session, slot)
    if not logged:
        today = (datetime.now(KST) - timedelta(hours=9)).date().isoformat()  # 하루는 오전 9시에 시작해요
        if prev.get("auth_error_notified") != today or not prev.get("auth_error"):
            if prev.get("auth_error_notified") != today:
                name = "RIOT_COOKIES" if slot == 1 else f"RIOT_COOKIES_{slot}"
                discord({"content": f"⚠️ **발로란트 상점 알림: {f'계정 {slot}의 ' if many else ''}라이엇 로그인 쿠키가 만료됐어요.**\n"
                                    f"가이드의 '쿠키 다시 등록하기' 순서대로 `{name}` 시크릿을 새로 넣어 주세요."})
            prev["auth_error_notified"] = today
            prev["auth_error"] = True
            out_dir.mkdir(parents=True, exist_ok=True)
            store_file.write_text(json.dumps(prev, ensure_ascii=False, indent=1), "utf-8")
        return "expired"

    access, ent, puuid, shard = logged
    account = fingerprint(puuid)
    for n in range(1, slot):
        f = account_dir(n) / "store.json"
        if (n == 1 or secret_of(n)) and f.exists() and account_of(json.loads(f.read_text("utf-8"))) == account:
            print(f"계정 {slot}: 계정 {n} 과 같은 계정이에요")
            return "same"
    changed = bool(prev) and account_of(prev) != account
    out_dir.mkdir(parents=True, exist_ok=True)

    version = get_json(session, "GET", "https://valorant-api.com/v1/version")["data"]["riotClientVersion"]
    h = {"Authorization": f"Bearer {access}", "X-Riot-Entitlements-JWT": ent,
         "X-Riot-ClientPlatform": CLIENT_PLATFORM, "X-Riot-ClientVersion": version}
    pd = f"https://pd.{shard}.a.pvp.net"

    try:
        store = get_json(session, "POST", f"{pd}/store/v3/storefront/{puuid}", headers=h, json={})
    except RuntimeError as e:
        print("v3 상점 조회 실패, v2 로 재시도:", e)
        store = get_json(session, "GET", f"{pd}/store/v2/storefront/{puuid}", headers=h)

    by_level = load_catalog(session)

    # 1-1) 진짜 가격 모으기. 라이엇이 전체 가격표(store/v1/offers)를 없애서,
    #      상점에 실제로 나온 스킨(오늘 상점 · 야시장 원가 · 번들 구성품)의 가격을 매일 모아 둬요.
    prices = {}
    try:
        prices = json.loads((DATA / "prices.json").read_text("utf-8")).get("skins", {})
    except Exception:  # noqa: BLE001
        pass
    before = len(prices)

    def remember(item_id, vp):
        info = by_level.get(str(item_id or "").lower())
        if info and vp:
            prices[info["skin"]] = int(vp)

    def vp_of(cost):
        return {k.lower(): v for k, v in (cost or {}).items()}.get(VP)

    for o in (store.get("SkinsPanelLayout") or {}).get("SingleItemStoreOffers") or []:
        for rw in o.get("Rewards") or [{"ItemID": o.get("OfferID")}]:
            remember(rw.get("ItemID"), vp_of(o.get("Cost")))
    for b in (store.get("BonusStore") or {}).get("BonusStoreOffers") or []:
        offer = b.get("Offer") or {}
        for rw in offer.get("Rewards") or []:
            remember(rw.get("ItemID"), vp_of(offer.get("Cost")))  # 야시장은 할인 전 원가
    fb = store.get("FeaturedBundle") or {}
    for bundle in (fb.get("Bundles") or ([fb["Bundle"]] if fb.get("Bundle") else [])):
        for it in bundle.get("Items") or []:
            if str(it.get("CurrencyID", VP)).lower() == VP:
                remember((it.get("Item") or {}).get("ItemID"), it.get("BasePrice"))
    print(f"스킨 가격 {len(prices)}개 (이번에 새로 {len(prices) - before}개)")
    (DATA / "prices.json").write_text(json.dumps({"updated_at": datetime.now(timezone.utc).isoformat(),
                                                 "skins": prices}, ensure_ascii=False), "utf-8")

    # 2) 일일 상점
    panel = store.get("SkinsPanelLayout", {})
    prices = {o["OfferID"].lower(): o.get("Cost", {}).get(VP) for o in panel.get("SingleItemStoreOffers", [])}
    daily = [describe(u, by_level, prices.get(u.lower())) for u in panel.get("SingleItemOffers", [])]
    now = datetime.now(timezone.utc)
    daily_ends = (now + timedelta(seconds=panel.get("SingleItemOffersRemainingDurationInSeconds", 0))).isoformat()

    # 3) 야시장
    night, night_ends = [], None
    bonus = store.get("BonusStore")
    if bonus:
        night_ends = (now + timedelta(seconds=bonus.get("BonusStoreRemainingDurationInSeconds", 0))).isoformat()
        for b in bonus.get("BonusStoreOffers", []):
            offer = b.get("Offer", {})
            rewards = offer.get("Rewards") or [{}]
            night.append(describe(rewards[0].get("ItemID", offer.get("OfferID", "")), by_level,
                                  b.get("DiscountCosts", {}).get(VP),
                                  base_price=offer.get("Cost", {}).get(VP), discount=b.get("DiscountPercent")))

    # 4) 지갑, 보유 스킨
    wallet = {}
    try:
        bal = get_json(session, "GET", f"{pd}/store/v1/wallet/{puuid}", headers=h).get("Balances", {})
        wallet = {"vp": bal.get(VP, 0), "rp": bal.get(RP, 0), "kc": bal.get(KC, 0)}
    except Exception as e:  # noqa: BLE001
        print("지갑 조회 실패:", e)
    owned = []
    try:
        ents = get_json(session, "GET", f"{pd}/store/v1/entitlements/{puuid}/{SKIN_LEVEL_TYPE}", headers=h)
        levels = {e["ItemID"].lower() for e in ents.get("Entitlements", [])}
        owned = sorted({by_level[l]["skin"] for l in levels if l in by_level})
    except Exception as e:  # noqa: BLE001
        print("보유 스킨 조회 실패:", e)

    # 계정이 여러 개면 디스코드 알림에 누구 상점인지 적어요 (이름은 디스코드에만 보내고 저장소에는 저장하지 않아요)
    who = ""
    if many:
        who = f"[계정 {slot}] "
        try:
            me = get_json(session, "PUT", f"{pd}/name-service/v2/players", headers=h, json=[puuid])[0]
            who = f"[{me['GameName']}#{me['TagLine']}] "
        except Exception:  # noqa: BLE001
            print("닉네임 조회 실패")

    # 5) 찜 확인
    for it in daily + night:
        it["wished"] = is_wished(it, wishlist)
    hits = [it for it in daily + night if it["wished"]]

    # 매시간 확인하므로 달력 날짜 대신 상점이 열린 날짜로 봐요. 자정이 지나도 같은 상점은 다시 알리지 않아요
    today = store_day(daily_ends) if daily else (datetime.now(KST) - timedelta(hours=9)).date().isoformat()
    hit_key = {it["level"] for it in hits}
    notified = {} if changed else prev.get("notified", {})
    told = set(notified.get("items") or []) if notified.get("date") == today else set()
    already = hit_key <= told  # 새로 뜬 찜이 있을 때만 알려요
    summary_date = None if changed else prev.get("daily_summary_date")

    if hits and not already:
        discord({"content": f"🎯 {who}**찜한 스킨이 상점에 떴어요!**",
                 "embeds": [embed(it, night=bool(it.get("discount"))) for it in hits][:10]})
        notified = {"date": today, "items": sorted(told | hit_key)}
    elif settings.get("notify_daily") and summary_date != today:
        discord({"content": f"🛒 {who}오늘의 발로란트 상점 ({today})",
                 "embeds": [embed(it, color=0x2B2D31) for it in daily]})

    history, others = update_history(prev, daily, daily_ends, account)
    out = {
        "account": account,
        "updated_at": now.isoformat(),
        "daily": daily, "daily_ends": daily_ends,
        "night": night, "night_ends": night_ends,
        "history": history,
        **({"other_history": others} if others else {}),
        "wallet": wallet, "hits": [it["name"] for it in hits],
        "notified": notified,
        "daily_summary_date": today if settings.get("notify_daily") else summary_date,
        "auth_error": False,
    }
    store_file.write_text(json.dumps(out, ensure_ascii=False, indent=1), "utf-8")
    if owned or changed:
        (out_dir / "owned.json").write_text(json.dumps({"skins": owned}, ensure_ascii=False), "utf-8")
    print("오늘 상점:", ", ".join(f"{d['name']}({d['price']})" for d in daily))
    print("찜 일치:", ", ".join(out["hits"]) or "없음")
    return "ok"


def main():
    DATA.mkdir(parents=True, exist_ok=True)
    pick = picked_slot()
    slots = [n for n in range(1, MAX_ACCOUNTS + 1) if n == 1 or secret_of(n)]
    for n in range(2, MAX_ACCOUNTS + 1):
        if n not in slots:
            cookie_file(n).unlink(missing_ok=True)  # 등록을 지운 계정의 로그인 정보는 남기지 않아요
    results = {}
    for n in ([pick] if pick else slots):
        if n not in slots:
            results[n] = "missing"
            continue
        try:
            results[n] = check(n, len(slots) > 1)
        except Exception as e:  # noqa: BLE001  한 계정이 실패해도 나머지는 계속 확인해요
            print(f"계정 {n} 확인 실패:", e)
            results[n] = "error"
    acc_file = DATA / "accounts.json"
    try:
        same = set(json.loads(acc_file.read_text("utf-8")).get("same", []))
    except (OSError, ValueError):
        same = set()
    same = {n for n in slots if results.get(n, "same" if n in same else "") == "same"}
    acc_file.write_text(json.dumps({
        "updated_at": datetime.now(timezone.utc).isoformat(), "req": os.environ.get("REQ", ""),
        "slots": [n for n in slots if n not in same], "same": sorted(same),
        "results": {str(n): r for n, r in results.items()}}, indent=1), "utf-8")
    print("결과:", results)
    if any(r in ("expired", "error") for r in results.values()) and not os.environ.get("HOURLY"):
        sys.exit(1)


if __name__ == "__main__":
    main()
