"""모의 운영 경과 집계 (공개용 숫자만).

    python tools/ops_summary.py --exec-dir <백업 미러의 logs/exec> [--since 2026-10-26] [--until YYYY-MM-DD] [--json]

- 읽기만 한다. 실행 프로그램이 남긴 요약(summary.csv)·그날 상태(state/{날짜}.json)·주문 의도(state/intents/{날짜}.json)·
  아침 기준가 대조(base_probe/{날짜}_compare.json)·감시 작업 로그(watchdog.log)·코드 갱신 로그(update.log)·하트비트(heartbeat.log).
- 출력은 개수·비율·날짜·시각만. 금액·손익·종목 코드·종목명·체결가·수량은 읽어도 내보내지 않는다.
- 경로·계좌·PC 이름은 이 파일에 적지 않는다 (--exec-dir 로 받음).
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import json
import re
import sys
from pathlib import Path

TREND = ("trend_sell", "trend_late")             # 추세 매도: 장 전(08:30 ~) + 개장 전에 못 보내 장중에 다시 보낸 것
SENT = {"ACCEPTED", "UNKNOWN", "REJECTED"}       # 서버에 보낸 주문 (NOT_SENT·SENDING 은 안 보냄·미확정)
TRADING_FROM, TRADING_UNTIL = "08:00:00", "15:45:00"   # 장중으로 보는 시간 (코드 갱신 금지 시간과 같음, 거래일만)


def jload(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def intents(d: Path, day: str) -> list[dict]:
    f = d / "state" / "intents" / f"{day}.json"
    if not f.is_file():
        return []
    o = jload(f)
    r = o if isinstance(o, list) else (o.get("records") or o.get("intents") or [])
    return [x for x in (r.values() if isinstance(r, dict) else r) if isinstance(x, dict)]


def log_times(path: Path, pattern: str) -> list[tuple[dt.datetime, str]]:
    out = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (.*)", line)
            if m and re.search(pattern, m.group(2)):
                out.append((dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"), m.group(2)))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--exec-dir", required=True, help="실행 기록 폴더 (백업 미러의 logs/exec, 읽기만)")
    ap.add_argument("--since", default="2026-10-26", help="모의투자 시작일")
    ap.add_argument("--until", default="9999-12-31")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    d = Path(a.exec_dir)

    rows = [r for r in csv.DictReader(open(d / "summary.csv", encoding="utf-8-sig"))
            if a.since <= r["date"] <= a.until and r["mode"].startswith("resident")]
    days = [r["date"] for r in rows]
    tdays = set(days)
    res: dict = {"기간": f"{days[0]} ~ {days[-1]}", "운영 거래일": len(days)}

    # 1 시장 필터·판정 신호
    res["시장 필터 통과일"] = sum(r["filter_ok"] == "True" for r in rows)
    recs = [dict(x, _day=day) for day in days for x in intents(d, day)]
    buys = [x for x in recs if x.get("side") == "buy"]
    res["판정 대상(전략) 매수 의도"] = sum(x.get("kind") not in ("점검용",) for x in buys)

    # 2 주문
    sent = [x for x in recs if x.get("status") in SENT]
    filled = [x for x in sent if (x.get("filled_qty") or 0) > 0]
    res["주문 전송"] = len(sent)
    res["주문 거부(REJECTED)"] = sum(x.get("status") == "REJECTED" for x in sent)
    res["응답 불명(UNKNOWN)"] = sum(x.get("status") == "UNKNOWN" for x in sent)
    res["체결 주문"] = len(filled)
    res["일부만 체결"] = sum(0 < (x.get("filled_qty") or 0) < (x.get("qty") or 0) for x in filled)
    res["미체결 취소"] = sum(bool(x.get("cancel")) or ((x.get("unfilled_qty") or 0) > 0 and x.get("status") == "ACCEPTED") for x in sent)
    res["매수 체결"] = sum(x.get("side") == "buy" for x in filled)
    res["손절 매도 체결"] = sum(x.get("stage") == "stop" for x in filled)
    res["추세 매도 체결"] = sum(x.get("stage") in TREND for x in filled)
    res["ㄴ 개장 뒤 다시 보낸 추세 매도 체결"] = sum(x.get("stage") == "trend_late" for x in filled)
    res["거부 (단계별)"] = dict(collections.Counter(f'{x["_day"]} {x.get("stage")}' for x in sent if x.get("status") == "REJECTED"))
    rebuy = 0
    for day in days:
        dr = [x for x in filled if x["_day"] == day]
        stops = {(x.get("code"), x.get("created") or "") for x in dr if x.get("stage") == "stop"}
        for c, t in stops:
            rebuy += any(x.get("side") == "buy" and x.get("code") == c and (x.get("created") or "") > t for x in dr)
    res["같은 날 손절 뒤 재매수"] = rebuy

    # 3 대조
    res["15:40 보유 수량 불일치 0"] = f"{sum(r['holdings_diff'] == '0' for r in rows)} / {len(rows)}"
    cash = [r for r in rows if r["cash_diff_ok"] in ("True", "False")]
    res["15:40 현금 대조 통과"] = f"{sum(r['cash_diff_ok'] == 'True' for r in cash)} / {len(cash)}"
    res["현금 대조 미통과일"] = [r["date"] for r in cash if r["cash_diff_ok"] == "False"]
    res["현금 대조 없음(도입 전)"] = [r["date"] for r in rows if r["cash_diff_ok"] not in ("True", "False")]
    same = [r["strategy_rerun_same_3of3"] == "True" and r["full_rerun_same_3of3"] == "True" for r in rows]
    res["동결 코드 대조 3/3 (두 장부)"] = f"{sum(same)} / {len(rows)}"
    n_all = n_same = n_days = 0
    diff_days, diff_event, diff_other = set(), 0, 0
    for day in days:
        f = d / "base_probe" / f"{day}_compare.json"
        if f.is_file():
            n_days += 1
            o = jload(f)
            events = set(o.get("krx_events") or [])
            for s in o.get("slots", {}).values():
                n_all += s.get("base_present_in_krx") or 0
                n_same += s.get("same_as_krx") or 0
                for c in s.get("differs_sample") or {}:
                    diff_days.add(day)
                    if c in events:
                        diff_event += 1
                    else:
                        diff_other += 1
    res["아침 기준가 측정 KRX 일치"] = (f"{n_same:,} / {n_all:,} ({n_same / n_all:.3%}, {n_days}일 x 4회차)" if n_all else "-")
    res["기준가 다른 건"] = {"그날 거래소 이벤트 종목": diff_event, "그 밖": diff_other, "날": sorted(diff_days)}

    # 4 매수 차단·재시작
    res["신규 매수 막힌 날"] = [(r["date"], r["buy_skip_reason"] or r["buy_block"]) for r in rows if r["new_buy_ok"] != "True"]
    restarts = [t for t, _ in log_times(d / "watchdog.log", r"^restart:") if a.since <= t.strftime("%Y-%m-%d") <= a.until]
    died = {t for t, m in log_times(d / "watchdog.log", r"^restart: old pid \d+ not alive")}
    upd = [t for t, _ in log_times(d / "update.log", r"\[코드 갱신 (완료|실패)\]")]
    hb = [t for t, _ in log_times(d / "heartbeat.log", r".")]
    kinds = collections.Counter()
    detail = []
    for t in restarts:
        if any(abs((t - u).total_seconds()) <= 120 for u in upd):
            k = "코드 갱신 반영"
        elif t in died:
            prev = max((h for h in hb if h < t), default=None)
            gap = (t - prev).total_seconds() / 60 if prev else 0
            k = "재부팅·전원 (로그온 때 감시 작업이 켬)" if t.second or t.minute % 5 else "프로세스 종료"
            detail.append(f"{t:%m-%d %H:%M} 하트비트 공백 {gap:.0f}분")
        else:
            k = "그 밖"
        kinds[k] += 1
    res["상주 재시작"] = dict(kinds, 합=len(restarts))
    res["재부팅·전원 재시작 상세"] = detail
    res["코드 갱신 시험 실패로 되돌림"] = len(log_times(d / "update.log", r"\[코드 갱신 실패\]"))
    intraday = [t for t in restarts if t.strftime("%Y-%m-%d") in tdays and TRADING_FROM <= t.strftime("%H:%M:%S") <= TRADING_UNTIL]
    multi = []
    for day in days:
        f = d / "state" / f"{day}.json"
        if f.is_file() and len(jload(f).get("core_starts") or []) > 1:
            multi.append(day)
    res["장중 재시작"] = len(intraday)
    res["하루 시작이 두 번 이상인 날"] = multi

    # 5 거래시간 변경일
    special = []
    for day in days:
        f = d / "state" / f"{day}.json"
        s = jload(f) if f.is_file() else {}
        sh = s.get("special_hours") or {}
        if sh.get("special"):
            dr = [x for x in recs if x["_day"] == day]

            def span(xs):
                ts = sorted((x.get("created") or "")[:8] for x in xs if x.get("created"))
                return f"{ts[0]}~{ts[-1]}" if ts else "-"
            slots = sorted(jload(d / "base_probe" / f"{day}_compare.json").get("slots", {})) \
                if (d / "base_probe" / f"{day}_compare.json").is_file() else []
            special.append({"날짜": day, "정규장": f"{sh.get('open')}~{sh.get('close')}", "확정": sh.get("confirmed"),
                            "매수 주문": span([x for x in dr if x.get("side") == "buy"]),
                            "추세 매도 주문": span([x for x in dr if x.get("stage") in TREND]),
                            "손절 주문": span([x for x in dr if x.get("stage") == "stop"]),
                            "정산": ((s.get("settlement") or {}).get("time") or "-"),
                            "기준가 측정 회차": slots})
    res["거래시간 변경일"] = special

    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        for k, v in res.items():
            print(f"{k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
