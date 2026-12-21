"""발로란트 일일 상점 확인 + 디스코드 알림.

GitHub Actions 에서 매일 실행됩니다. 필요한 환경 변수(= GitHub Secrets):
  RIOT_COOKIES         라이엇 로그인 쿠키 (Cookie-Editor JSON 내보내기 또는 "ssid=...; clid=..." 형식)
  DISCORD_WEBHOOK_URL  디스코드 웹훅 주소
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


def load_cached_cookies() -> dict:
    if not COOKIE_CACHE.exists():
        return {}
    try:
        return json.loads(_fernet().decrypt(COOKIE_CACHE.read_bytes()))
    except (InvalidToken, ValueError):
        return {}


def save_cached_cookies(cookies: dict) -> None:
    COOKIE_CACHE.parent.mkdir(parents=True, exist_ok=True)
    COOKIE_CACHE.write_bytes(_fernet().encrypt(json.dumps(cookies).encode()))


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


# ---------------------------------------------------------------- 메인

def main():
    DATA.mkdir(parents=True, exist_ok=True)
    wl_file = DATA / "wishlist.json"
    settings = json.loads(wl_file.read_text("utf-8")) if wl_file.exists() else {}
    wishlist = settings.get("skins", [])
    prev = json.loads((DATA / "store.json").read_text("utf-8")) if (DATA / "store.json").exists() else {}

    session = requests.Session(impersonate="chrome")

    # 1) 로그인: 지난번에 갱신해 둔 쿠키 → 시크릿에 넣은 쿠키 순서로 시도
    candidates = [("cache", load_cached_cookies()), ("secret", parse_cookies(os.environ.get("RIOT_COOKIES", "")))]
    login = None
    for name, cookies in candidates:
        if not cookies:
            continue
        try:
            login = riot_login(session, cookies)
            print(f"로그인 성공 ({name} 쿠키)")
            break
        except AuthExpired as e:
            print(f"{name} 쿠키로 로그인 실패: {e}")
    if not login:
        today = datetime.now(KST).date().isoformat()
        if prev.get("auth_error_notified") != today:
            discord({"content": "⚠️ **발로란트 상점 알림: 라이엇 로그인 쿠키가 만료됐어요.**\n"
                                "가이드의 '쿠키 다시 등록하기' 순서대로 `RIOT_COOKIES` 시크릿을 새로 넣어 주세요."})
            prev["auth_error_notified"] = today
            prev["auth_error"] = True
            (DATA / "store.json").write_text(json.dumps(prev, ensure_ascii=False, indent=1), "utf-8")
        sys.exit(1)

    access, ent, puuid, shard, new_cookies = login
    save_cached_cookies(new_cookies)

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

    # 1-1) 모든 스킨의 진짜 가격 (상점 판매 목록에서). 배틀패스·이벤트 스킨처럼 상점에서 안 파는 건 없어요.
    #      실패해도 이유를 prices.json 에 적어 둬서 웹앱/점검 때 볼 수 있게 해요.
    price_info = {"updated_at": datetime.now(timezone.utc).isoformat(), "skins": {}, "tried": []}
    old_prices = {}
    try:
        old_prices = json.loads((DATA / "prices.json").read_text("utf-8")).get("skins", {})
    except Exception:  # noqa: BLE001
        pass
    for url in (f"{pd}/store/v1/offers/", f"{pd}/store/v1/offers"):
        try:
            r = session.get(url, headers=h, timeout=30)
            note = {"url": url.replace(pd, "pd"), "status": r.status_code}
            if r.status_code >= 400:
                note["body"] = r.text[:200]
                price_info["tried"].append(note)
                continue
            offers = r.json().get("Offers") or []
            prices = {}
            for o in offers:
                cost = {k.lower(): v for k, v in (o.get("Cost") or {}).items()}
                vp = cost.get(VP)
                for rw in o.get("Rewards") or []:
                    info = by_level.get(str(rw.get("ItemID", "")).lower())
                    if vp and info:
                        # 레벨 1(기본) 가격을 우선, 없으면 아무 레벨이나
                        if info.get("base_level") or info["skin"] not in prices:
                            prices[info["skin"]] = vp
            note.update({"offers": len(offers), "matched": len(prices)})
            price_info["tried"].append(note)
            if prices:
                price_info["skins"] = prices
                break
        except Exception as e:  # noqa: BLE001
            price_info["tried"].append({"url": url.replace(pd, "pd"), "error": str(e)[:200]})
    if not price_info["skins"] and old_prices:
        price_info["skins"] = old_prices  # 이번에 실패하면 지난번 가격을 그대로 써요
    print("스킨 가격:", len(price_info["skins"]), "개 /", price_info["tried"])
    (DATA / "prices.json").write_text(json.dumps(price_info, ensure_ascii=False), "utf-8")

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

    # 5) 찜 확인
    for it in daily + night:
        it["wished"] = is_wished(it, wishlist)
    hits = [it for it in daily + night if it["wished"]]

    today = datetime.now(KST).date().isoformat()
    hit_key = sorted(it["level"] for it in hits)
    already = prev.get("notified", {}).get("date") == today and prev.get("notified", {}).get("items") == hit_key
    notified = prev.get("notified", {})

    if hits and not already:
        discord({"content": "🎯 **찜한 스킨이 상점에 떴어요!**",
                 "embeds": [embed(it, night=bool(it.get("discount"))) for it in hits][:10]})
        notified = {"date": today, "items": hit_key}
    elif settings.get("notify_daily") and prev.get("daily_summary_date") != today:
        discord({"content": f"🛒 오늘의 발로란트 상점 ({today})",
                 "embeds": [embed(it, color=0x2B2D31) for it in daily]})

    out = {
        "updated_at": now.isoformat(),
        "daily": daily, "daily_ends": daily_ends,
        "night": night, "night_ends": night_ends,
        "wallet": wallet, "hits": [it["name"] for it in hits],
        "notified": notified,
        "daily_summary_date": today if settings.get("notify_daily") else prev.get("daily_summary_date"),
        "auth_error": False,
    }
    (DATA / "store.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), "utf-8")
    if owned:
        (DATA / "owned.json").write_text(json.dumps({"skins": owned}, ensure_ascii=False), "utf-8")
    print("오늘 상점:", ", ".join(f"{d['name']}({d['price']})" for d in daily))
    print("찜 일치:", ", ".join(out["hits"]) or "없음")


if __name__ == "__main__":
    main()
