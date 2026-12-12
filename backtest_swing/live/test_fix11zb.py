import os, sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import testguard; testguard.install()  # noqa: E401,E402,E702  (첫 줄 유지)
"""
11ZB: 전날 공식 일봉이 늦은 날 전날 15:30 1분봉 종가로 본 그날 이벤트 판단(손절가 x k)을 공식 일봉이 들어온 뒤 공식 종가로 다시 본다.
2026-12-11 재현: 12-10 공식 시세가 08:59 에야 들어옴 -> 08:50 기준가 확인이 15:30 1분봉 종가(990020 32,400·990013 46,950)와 기준가
(31,750·46,350 = 공식 종가, 이벤트 없음)로 k 0.9799·0.9872 을 만들어 손절가를 내림 (19,816 -> 19,418, 45,610 -> 45,027), 공식 일봉이 들어와도 그대로.
가짜 시계·가짜 서버·가짜 원주가 일봉, 실제 호출 없음.

  python -m unittest backtest_swing/live/test_fix11zb.py -v
"""
import os  # noqa: E402
os.environ["LIVE_CONFIG"] = "example"  # 시험은 로컬 config.json 을 읽지 않음 (config.example.json 만)
import json  # noqa: E402
import unittest  # noqa: E402

import pandas as pd  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_codex as TC  # noqa: E402
import positions as P  # noqa: E402

PREV, TODAY = "2026-10-23", "2026-10-26"


def held(close_1530, stop, **kw):
    return {"qty": 38, "trade_id": "x", "entry_date": "2026-10-01", "kind": "본래", "stop_price": stop, "stop_temp": False, "stop_basis": "시험",
            "judged_on": PREV, "judged_by": "15:30 1분봉", "close_1530": close_1530, "trend_sell_next_open": False, "base_seen": PREV, **kw}


class Base(TC.Base):
    def setUp(self):
        super().setUp()
        saved = P.raw_daily
        self.addCleanup(setattr, P, "raw_daily", saved)
        self.closes = {}  # {code: {날짜: 공식 원주가 종가}}
        P.raw_daily = lambda code: pd.DataFrame({"timestamp": pd.to_datetime(list(self.closes.get(code, {}))),
                                                 "close": list(self.closes.get(code, {}).values())})

    def official(self, code, close, day=PREV):
        self.closes.setdefault(code, {"2026-10-22": close})[day] = close

    def pos(self):
        with open(self.R.POSITIONS, encoding="utf-8") as f:
            return json.load(f)

    def provisional(self, res, bases, final=False, source="08:30 장 전 시세"):
        """전날 공식 일봉이 없을 때 기준가 확인 (전날 종가 = 15:30 1분봉 종가)"""
        pos = res.positions()
        res.held_base_check(pos, bases, source, final=final)
        return self.pos()


class Recheck(Base):
    def test_1211_replay_spurious_event_is_undone(self):
        """12-11: 이벤트 없는데 15:30 1분봉 종가로 내린 손절가 -> 공식 종가가 들어오면 원래대로, stop_adjust 지움, 알림"""
        P.save(self.R.POSITIONS, {"held": {"990020": held(32400.0, 19815.6), "990013": held(46950.0, 45610.0)}, "next_open_sells": {}})
        self.closes = {"990020": {"2026-10-22": 30300.0}, "990013": {"2026-10-22": 45900.0}}  # 전날(10-23) 공식 일봉 아직 없음
        res = self.started("08:50:00")
        p = self.provisional(res, {"990020": 31750.0, "990013": 46350.0})
        self.assertAlmostEqual(p["held"]["990020"]["stop_price"], 19815.6 * 31750 / 32400, 6)         # 잠정 (12-11 과 같음)
        self.assertAlmostEqual(p["held"]["990013"]["stop_price"], 45610.0 * 46350 / 46950, 6)
        self.assertIn(P.SRC_1530, p["held"]["990020"]["stop_adjust"][0]["source"])
        res.official_vs_1530()                                                                          # 공식 일봉 아직 없음 -> 그대로
        self.assertAlmostEqual(self.pos()["held"]["990020"]["stop_price"], 19815.6 * 31750 / 32400, 6)
        self.official("990020", 31750.0)
        self.official("990013", 46350.0)
        self.judged.update({"990020": {"close": 31750.0, "stop": 1.0, "trend": False, "basis": "수정주가 일봉"},
                            "990013": {"close": 46350.0, "stop": 1.0, "trend": True, "basis": "수정주가 일봉"}})
        res.official_vs_1530()
        p = self.pos()
        for c, stop in (("990020", 19815.6), ("990013", 45610.0)):
            h = p["held"][c]
            self.assertAlmostEqual(h["stop_price"], stop, 6)
            self.assertEqual(h["stop_adjust"], [])
            self.assertEqual(P.events_k(h, PREV, TODAY), 1.0)
            self.assertFalse(h["base_check"]["adjusted"])
            self.assertEqual((h["base_check"]["prev_close"], h["base_check"]["k"]), (h["close_official"], 1.0))
            self.assertTrue(h["base_check"]["rechecked"])
        self.assertTrue(p["held"]["990013"]["trend_sell_next_open"])                                    # 추세 판단은 공식 일봉대로 (그대로)
        self.assertEqual(sum(a.startswith("[이벤트 손절가 재확인]") for a in self.alerts), 2)
        self.assertEqual(sorted(res.day.s["base_recheck"][0]["codes"]), ["990013", "990020"])
        n = len(self.alerts)
        res.official_vs_1530()                                                                          # 한 번만
        self.assertAlmostEqual(self.pos()["held"]["990020"]["stop_price"], 19815.6, 6)
        self.assertEqual(len(self.alerts), n)

    def test_real_event_k_uses_official_close(self):
        """진짜 이벤트 (기준가 30,000): 15:30 1분봉 종가 44,800 으로 본 k -> 공식 종가 45,000 의 k 로 바꿈"""
        P.save(self.R.POSITIONS, {"held": {"990012": held(44800.0, 42665.0)}, "next_open_sells": {}})
        self.closes = {"990012": {"2026-10-22": 44000.0}}
        res = self.started("08:50:00")
        self.provisional(res, {"990012": 30000.0})
        self.official("990012", 45000.0)
        self.judged["990012"] = {"close": 45000.0, "stop": 1.0, "trend": False, "basis": "수정주가 일봉"}
        res.official_vs_1530()
        h = self.pos()["held"]["990012"]
        self.assertAlmostEqual(h["stop_price"], 42665.0 * 30000 / 45000, 6)
        self.assertEqual(len(h["stop_adjust"]), 1)
        self.assertEqual((h["stop_adjust"][0]["prev_close"], h["stop_adjust"][0]["prev_close_1530"]), (45000.0, 44800.0))
        self.assertAlmostEqual(P.events_k(h, PREV, TODAY), 30000 / 45000, 9)
        self.assertTrue(h["base_check"]["adjusted"])
        self.assertTrue(P.base_final(h, TODAY))

    def test_missed_event_is_applied(self):
        """15:30 1분봉 종가로는 이벤트 없음 (기준가 = 1분봉 종가) 이었는데 공식 종가로는 이벤트 -> 손절가 x k, 그날 확인 끝"""
        P.save(self.R.POSITIONS, {"held": {"990020": held(31750.0, 19815.6)}, "next_open_sells": {}})
        self.closes = {"990020": {"2026-10-22": 30300.0}}
        res = self.started("09:00:00")
        p = self.provisional(res, {"990020": 31750.0}, final=True, source="손절 감시 시세")
        self.assertEqual(p["held"]["990020"]["stop_price"], 19815.6)
        self.official("990020", 32400.0)
        self.judged["990020"] = {"close": 32400.0, "stop": 1.0, "trend": False, "basis": "수정주가 일봉"}
        res.official_vs_1530()
        h = self.pos()["held"]["990020"]
        self.assertAlmostEqual(h["stop_price"], 19815.6 * 31750 / 32400, 6)
        self.assertEqual([x["date"] for x in h["stop_adjust"]], [TODAY])
        self.assertTrue(P.base_final(h, TODAY))

    def test_raised_stop_duty_released(self):
        """15:30 1분봉 종가가 낮아 손절가를 올린 잠정 k 로 생긴 손절 의무: 공식 종가로 내린 손절가 <= 현재가, 보낸 주문 없음 -> 해제"""
        P.save(self.R.POSITIONS, {"held": {"990020": held(31500.0, 19815.6)}, "next_open_sells": {}})
        self.closes = {"990020": {"2026-10-22": 30300.0}}
        res = self.started("09:00:00")
        p = self.provisional(res, {"990020": 31750.0}, final=True, source="손절 감시 시세")
        raised = p["held"]["990020"]["stop_price"]
        self.assertGreater(raised, 19900)
        p["sell_duty"] = {"990020": {"kind": "stop", "stop": raised, "since": TODAY}}
        p["next_open_sells"] = {}
        P.save(self.R.POSITIONS, p)
        self.quotes["990020"] = 19900.0
        self.official("990020", 31750.0)
        self.judged["990020"] = {"close": 31750.0, "stop": 1.0, "trend": False, "basis": "수정주가 일봉"}
        res.official_vs_1530()
        p = self.pos()
        self.assertAlmostEqual(p["held"]["990020"]["stop_price"], 19815.6, 6)
        self.assertNotIn("990020", p.get("sell_duty", {}))
        self.assertIn("990020", res.day.s["base_recheck"][0]["released"])


class RecheckNextDay(Base):
    def setUp(self):
        super().setUp()
        self.clk.t = pd.Timestamp("2026-10-27 08:00:00")

    def test_old_record_repaired_next_day(self):
        """반영 전 날짜의 잠정 기록 (서브 PC 990020 의 12-11 기록): 다음 거래일 공식 일봉 재판단 때 그 전날 공식 종가로 다시 -> 손절가 원래대로"""
        h = held(32550.0, 19815.6 * 31750 / 32400, judged_on=TODAY, base_seen=TODAY)
        h["stop_adjust"] = [{"date": TODAY, "at": "08:50:02", "source": f"08:30 장 전 시세 (전날 종가: {P.SRC_1530})", "base": 31750.0,
                             "prev_close": 32400.0, "k": 0.979938, "stop_before": 19815.6, "stop_after": h["stop_price"]}]
        h["base_check"] = {**h["stop_adjust"][0], "adjusted": True, "final": False}
        P.save(self.R.POSITIONS, {"held": {"990020": h}, "next_open_sells": {}})
        self.closes = {"990020": {"2026-10-22": 30300.0, "2026-10-23": 31750.0}}                         # 10-26 공식 일봉은 아직 없음
        res = self.started("08:10:00")
        self.assertEqual(str(res.day.date.date()), "2026-10-27")
        res.official_vs_1530()
        h = self.pos()["held"]["990020"]
        self.assertAlmostEqual(h["stop_price"], 19815.6, 6)
        self.assertEqual(h["stop_adjust"], [])
        self.assertEqual(h["base_rechecked"][0]["date"], TODAY)
