"""발로란트 대회(VCT 등) 일정 · 결과 · 선수 킬뎃 · 경기 영상 링크 모으기.

데이터 출처: vlr.gg (비공식, vlrdevapi 라이브러리로 읽어요). 라이엇 로그인은 필요 없어요.
결과: docs/data/esports.json
"""

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vlrdevapi import VLRClient

OUT = Path(__file__).resolve().parent.parent / "docs" / "data" / "esports.json"
UPCOMING_MAX = 80   # 예정 경기 최대 개수
RESULTS_MAX = 40    # 이번에 새로 읽는 지난 경기 수
KEEP_RESULTS = 120  # 예전 결과도 이만큼 모아 둬요 (대회별로 골라 보기용)
BIG = ("champions tour", "vct", "champions", "masters", "game changers", "challengers")


def iso(dt):
    if not dt:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def link(url, sid):
    if url and url.startswith("http"):
        return url
    return f"https://www.vlr.gg{url}" if url else f"https://www.vlr.gg/{sid}"


def team(t):
    if not t:
        return {"name": "미정", "tag": ""}
    out = {"name": t.name or "미정", "tag": t.tag or "", "tid": getattr(t, "id", 0) or 0}
    if getattr(t, "score", None) is not None:
        out["score"] = t.score
    if getattr(t, "is_winner", None) is not None:
        out["win"] = bool(t.is_winner)
    return out


def start_time(m, now):
    """vlr.gg 의 남은 시간(eta, 예: '3h 5m')이 하루 안쪽이면 그걸로 시작 시각을 계산해요 (더 정확해요)."""
    eta = (m.eta or "").strip()
    parts = re.findall(r"(\d+)\s*([wdhm])", eta)
    if parts and not any(u in "wd" for _, u in parts):
        mins = sum(int(n) * (60 if u == "h" else 1) for n, u in parts)
        t = now + timedelta(minutes=mins)
        return t.replace(second=0, microsecond=0, minute=(t.minute // 5) * 5).isoformat()
    return iso(m.datetime)


def fix_logo(url):
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("/"):
        return "https://www.vlr.gg" + url
    return url


def is_big(event):
    e = (event or "").lower()
    return any(k in e for k in BIG)


def player_rows(tp):
    rows = []
    for p in tp.players:
        o = p.stats.overall
        rows.append({"name": p.name, "agents": p.agents, "k": o.kills, "d": o.deaths, "a": o.assists,
                     "acs": round(o.acs) if o.acs is not None else None,
                     "rating": o.rating, "adr": round(o.adr) if o.adr is not None else None})
    rows.sort(key=lambda r: -(r["acs"] or 0))
    return {"team": tp.team_short or tp.team_name, "players": rows}


def stream_list(v):
    """중계 채널 목록. 한국어(kr) 중계를 맨 앞으로, 공식 중계를 그다음으로 정렬해요."""
    out = [{"label": s.channel or s.platform, "url": s.url, "platform": s.platform,
            "country": (s.country_code or "").lower(), "type": s.stream_type}
           for s in v.streams if s.url]
    out.sort(key=lambda x: (x["country"] != "kr", x["type"] != "broadcast"))
    return out[:8]


def result_details(client, sid):
    d = {}
    try:
        info = client.series.info(series_id=sid)
        d["logo1"], d["logo2"] = fix_logo(info.team1.logo_url), fix_logo(info.team2.logo_url)
        d["best_of"] = info.best_of
        d["maps"] = [{"map": g.map_name, "s1": g.team1_score, "s2": g.team2_score, "game_id": g.game_id}
                     for g in getattr(info, "games", []) or [] if getattr(g, "played", True)]
    except Exception as e:  # noqa: BLE001
        print("경기 정보 실패", sid, e)
    try:
        ps = client.series.players(series_id=sid, game_id="all")
        d["stats"] = [player_rows(ps.team1), player_rows(ps.team2)]
        d["map_stats"] = [{"map": m.map_name, "stats": [player_rows(m.team1), player_rows(m.team2)]}
                          for m in (ps.maps or [])]
    except Exception as e:  # noqa: BLE001
        print("선수 기록 실패", sid, e)
    try:
        v = client.series.vods(series_id=sid)
        d["vods"] = [{"label": x.label, "url": x.url, "platform": x.platform, "map": x.map_number}
                     for x in v.vods if x.url]
        d["streams"] = stream_list(v)
    except Exception as e:  # noqa: BLE001
        print("영상 링크 실패", sid, e)
    return d


def main():
    prev = json.loads(OUT.read_text("utf-8")) if OUT.exists() else {}
    old_results = {r["id"]: r for r in prev.get("results", [])}
    out = {"updated_at": datetime.now(timezone.utc).isoformat(), "req": os.environ.get("REQ", ""),
           "source": "vlr.gg", "live": [], "upcoming": [], "results": []}

    with VLRClient(timeout=30) as client:
        try:
            for m in client.matches.live().matches:
                sid = m.match_id
                item = {"id": sid, "url": link(m.url, sid),
                        "event": m.event, "stage": getattr(m, "stage", ""), "t1": team(m.team1), "t2": team(m.team2),
                        "big": is_big(m.event)}
                try:
                    v = client.series.vods(series_id=sid)
                    item["streams"] = stream_list(v)
                except Exception as e:  # noqa: BLE001
                    print("생중계 링크 실패", sid, e)
                out["live"].append(item)
        except Exception as e:  # noqa: BLE001
            print("생중계 목록 실패:", e)

        try:
            ups = client.matches.upcoming(page=1).matches
            try:
                ups += client.matches.upcoming(page=2).matches
            except Exception as e:  # noqa: BLE001
                print("예정 경기 2쪽 실패:", e)
            for m in ups[:UPCOMING_MAX]:
                out["upcoming"].append({
                    "id": m.match_id, "url": link(m.url, m.match_id),
                    "event": m.event, "stage": m.stage, "time": start_time(m, datetime.now(timezone.utc)), "eta": m.eta,
                    "t1": team(m.team1), "t2": team(m.team2), "big": is_big(m.event)})
        except Exception as e:  # noqa: BLE001
            print("예정 경기 실패:", e)
            out["upcoming"] = prev.get("upcoming", [])
            out["upcoming_error"] = True

        try:
            done = client.matches.completed(page=1).matches
            try:
                done += client.matches.completed(page=2).matches
            except Exception as e:  # noqa: BLE001
                print("지난 경기 2쪽 실패:", e)
            for m in done[:RESULTS_MAX]:
                sid = m.match_id
                item = {"id": sid, "url": link(m.url, sid),
                        "event": m.event, "stage": m.stage, "time": iso(m.datetime),
                        "t1": team(m.team1), "t2": team(m.team2), "big": is_big(m.event)}
                old = old_results.get(sid)
                if old and old.get("stats") and (old.get("vods") or old.get("vods_checked", 0) >= 3):
                    item.update({k: old[k] for k in old if k not in item})  # 이미 다 모은 경기는 다시 안 읽어요
                else:
                    item.update(result_details(client, sid))
                    # 영상은 경기 끝나고 조금 뒤에 올라와서 몇 번 더 확인해요
                    item["vods_checked"] = (old or {}).get("vods_checked", 0) + 1 if item.get("vods") is not None else 0
                out["results"].append(item)
            seen = {r["id"] for r in out["results"]}
            out["results"] += [r for r in prev.get("results", []) if r["id"] not in seen]
            out["results"] = sorted(out["results"], key=lambda r: r.get("time") or "", reverse=True)[:KEEP_RESULTS]
        except Exception as e:  # noqa: BLE001
            print("지난 경기 실패:", e)
            out["results"] = prev.get("results", [])
            out["results_error"] = True

    # 팀 로고: 한 번 찾은 로고는 기억해 두고, 모르는 팀만 경기 정보를 열어서 찾아요 (그림은 vlr.gg 주소로만 연결)
    logos = dict(prev.get("logos") or {})
    for r in out["results"]:
        for t, k in ((r["t1"], "logo1"), (r["t2"], "logo2")):
            if t.get("tid") and r.get(k):
                logos[str(t["tid"])] = r[k]
    lookups = 0
    with VLRClient(timeout=30) as client:
        for m in out["live"] + out["upcoming"]:
            need = [t for t in (m["t1"], m["t2"]) if t.get("tid") and str(t["tid"]) not in logos]
            if not need or lookups >= 25:
                continue
            lookups += 1
            try:
                info = client.series.info(series_id=m["id"])
                for t, st in ((m["t1"], info.team1), (m["t2"], info.team2)):
                    if t.get("tid") and st.logo_url:
                        logos[str(t["tid"])] = fix_logo(st.logo_url)
            except Exception as e:  # noqa: BLE001
                print("로고 찾기 실패", m["id"], e)
    for m in out["live"] + out["upcoming"] + out["results"]:
        for t in (m["t1"], m["t2"]):
            if t.get("tid") and logos.get(str(t["tid"])):
                t["logo"] = logos[str(t["tid"])]
    out["logos"] = logos

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False), "utf-8")
    print(f"생중계 {len(out['live'])} · 예정 {len(out['upcoming'])} · 결과 {len(out['results'])}")


if __name__ == "__main__":
    main()
