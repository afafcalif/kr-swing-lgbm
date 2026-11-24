import os, sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import testguard; testguard.install()  # noqa: E401,E402,E702  (첫 줄 유지)
"""
11W P (Codex 확인 <커밋>..<커밋>): 계좌 TR 1.2초 묶음 때문에 마감 직전 회차의 계좌 조회가 마감 뒤에 끝나 전송을 버리던 것 (<커밋> 전에는 전송됨).
전송 여부 = 회차 시작 시각(결정 시각)이 창 안 + 지금이 거래소 기준 절대 상한 전 (추세 매도 = 장 시작 10초 전, 매수·손절 = 장 마감 동시호가 끝 10초 전).
결정 시각이 창 밖이면 예전처럼 안 보냄, 거부 1초 뒤·유량 재시도는 지금 시각 기준 그대로 (새로 생기는 주문 없음). 조회 대기 상한 = max(5초, 간격 x 2).
가짜 서버·가짜 시계 (공용 제한기 실전 설정 + 조회 응답 지연 주입), 실제 호출 없음.

  python -m unittest backtest_swing/live/test_fix11wp.py -v
"""
import os  # noqa: E402
os.environ["LIVE_CONFIG"] = "example"  # 시험은 로컬 config.json 을 읽지 않음 (config.example.json 만)
import copy  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402

import pandas as pd  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_codex import Base, bal_row  # noqa: E402
from test_orders import PLAN, FakeClock, FakeKiwoom, sends  # noqa: E402
import common as C  # noqa: E402
import orders as O  # noqa: E402
import positions as P  # noqa: E402
import settings  # noqa: E402
import state as S  # noqa: E402

LIMITS = json.load(open(settings.EXAMPLE, encoding="utf-8"))["rate_limits"]
HELD = {"990011": {"qty": 28, "trade_id": "990011-2026-10-20-1", "entry_date": "2026-10-20", "stop_price": 30000.0, "kind": "본래",
                   "avg_price": 31000.0, "entry_price": 31000.0},
        "005930": {"qty": 10, "trade_id": "005930-2026-10-21-2", "entry_date": "2026-10-21", "stop_price": 50000.0, "kind": "점검용",
                   "avg_price": 52000.0, "entry_price": 52000.0}}
ORDER_TRS = ("kt10000", "kt10001", "kt10003")


def order_times(fk):
    return [t for t, x, _ in fk.calls if x in ORDER_TRS]


class Delay(Base):
    """상주 tick 경로 + 공용 제한기(실전 설정, 가짜 시계) + 계좌 조회 응답 지연"""

    def resident(self):
        res = super().resident()
        res.new_broker = lambda: O.Broker(self.fk, allow_orders=True, env="prod")
        return res

    def gate_and_delay(self, at, read_lat=0.3, limits=None):
        """하루 시작(start_core 의 계좌 조회) 뒤에 켬: 제한기 기록을 비우고 시계를 at 으로"""
        C.RateGate.configure(limits or LIMITS, clock=lambda: self.clk().timestamp(), sleep=self.clk.sleep)
        self.addCleanup(C.RateGate.configure, {}, time.time, time.sleep)
        orig = self.fk.request

        def req(tr_code, *a, **k):
            r = orig(tr_code, *a, **k)
            if tr_code in ("kt00018", "kt00001"):
                self.clk.sleep(read_lat)                                           # 응답까지 걸린 시간
            return r
        self.fk.request = req
        self.clk.at(at)

    def stop_day(self):
        P.save(self.R.POSITIONS, {"held": copy.deepcopy(HELD), "next_open_sells": {}, "trade_seq": 2,
                                  "sell_duty": {"990011": O.new_duty("stop", "2026-10-26 15:10:00", "현재가 29000 < 손절가 30000", price=29000.0, stop=30000.0)},
                                  "qty_synced": {"date": "2026-10-23", "time": "15:41:00", "by": "15:40"}})
        self.fk.balance_rows = [bal_row("990011", 28, avg=31000, sellable=28), bal_row("005930", 10, avg=52000, sellable=10)]
        self.quotes.update({"990011": 29000.0, "005930": 51000.0})

    def trend_day(self):
        P.save(self.R.POSITIONS, {"held": {"990011": copy.deepcopy(HELD["990011"])}, "trade_seq": 1,
                                  "next_open_sells": {"990011": {"reason": "추세 매도", "since": "2026-10-23", "attempts": 1, "last_status": "NOT_SENT"}},
                                  "sell_duty": {"990011": O.new_duty("trend", "2026-10-23 15:40:00", "추세 매도")},
                                  "qty_synced": {"date": "2026-10-23", "time": "15:41:00", "by": "15:40"}})
        self.fk.balance_rows = [bal_row("990011", 28, avg=31000, sellable=28)]


class Repro(Delay):
    def test_1_last_stop_cycle_two_pages_sent_after_1529(self):
        """15:28:58.6 시작한 마지막 손절 회차, 잔고 두 쪽 (쪽마다 응답 0.3초) -> 계좌 조회 15:29:00.1 완료 -> 보냄 (<커밋>: 생략)"""
        self.stop_day()
        self.fk.page_size = 1
        res = self.started("15:20:00", live=False)
        self.gate_and_delay("15:28:58.600")
        res.stop_minute(detect=False)
        sells = sends(self.fk, "kt10001")
        self.assertEqual([x[2]["ord_qty"] for x in sells], ["28"])
        self.assertTrue("15:29:00" < sells[0][0] < "15:29:50", sells[0][0])
        self.assertEqual(res.om.decide_at, None)                                   # 회차 밖으로 새지 않음

    def test_1_one_page_after_deposit_sent(self):
        """한 쪽이어도 직전 kt00001 이 15:28:58.9 에 나갔으면 같음"""
        self.stop_day()
        res = self.started("15:20:00", live=False)
        self.gate_and_delay("15:28:58.900")
        res.broker.deposit()                                                       # 15:28:58.9 (응답 15:28:59.2)
        self.clk.at("15:28:59.200")
        res.stop_minute(detect=False)                                              # kt00018 15:29:00.1 -> 응답 15:29:00.4
        self.assertEqual(len(sends(self.fk, "kt10001")), 1)

    def test_2_buy_tick_at_152758_sent_after_1528(self):
        """15:27:58.5 tick: 손절 감시 잔고 -> 매수 전 잔고·예수금 (1.2초 간격, 응답 0.3초) -> 15:28:01.5 -> 매수 보냄 (<커밋>: 생략)"""
        P.save(self.R.POSITIONS, {"held": {"005930": copy.deepcopy(HELD["005930"])}, "next_open_sells": {}, "trade_seq": 2,
                                  "sell_duty": {"005930": O.new_duty("stop", "2026-10-26 15:10:00", "손절", price=49000.0, stop=50000.0)},
                                  "qty_synced": {"date": "2026-10-23", "time": "15:41:00", "by": "15:40"}})
        self.fk.balance_rows = [bal_row("005930", 10, avg=52000, sellable=10)]  # 동시호가 손절 진행 중 (15:20 뒤 감시는 의무가 있을 때 계좌 조회)
        res = self.started("15:27:58.500")
        self.gate_and_delay("15:27:58.500")
        res.tick(self.clk())
        self.assertEqual([x for _, x, _ in self.fk.calls], ["kt00018", "kt10001", "kt00018", "kt00001", "kt10000"])
        buys = sends(self.fk, "kt10000")
        self.assertTrue("15:28:01" < buys[0][0] < "15:29:50", buys[0][0])
        self.assertEqual(res.om.records[-1]["status"], O.ACCEPTED)
        self.assertTrue(res.day.s["buy_decision"]["new_buy_ok"])

    def test_3_trend_resend_at_0859_sent(self):
        """08:59:00.000 마지막 추세 매도 다시 보내기 회차: 잔고 -> 예수금 1.2초 뒤 -> 08:59:01.5 -> 보냄 (<커밋>: 생략)"""
        self.trend_day()
        res = self.started("08:58:00", live=False)
        res.day.mark("trend_sell")
        self.gate_and_delay("08:59:00")
        res.tick(self.clk())
        sells = sends(self.fk, "kt10001")
        self.assertEqual([x[2]["ord_qty"] for x in sells], ["28"])
        self.assertTrue("08:59:00" < sells[0][0] < "08:59:50", sells[0][0])


class Caps(Delay):
    """절대 상한을 넘거나 결정 시각이 창 밖이면 보내지 않음 (마감 후 주문 없음)"""

    def test_stop_past_cap_not_sent(self):
        self.stop_day()
        self.fk.page_size = 1
        res = self.started("15:20:00", live=False)
        self.gate_and_delay("15:28:58.600", read_lat=26.0)                         # 두 번째 쪽 응답 15:29:51.8
        res.stop_minute(detect=False)
        self.assertEqual(order_times(self.fk), [])

    def test_stop_decided_after_window_not_sent(self):
        self.stop_day()
        res = self.started("15:20:00", live=False)
        self.gate_and_delay("15:29:00")
        res.stop_minute(detect=False)
        self.assertEqual(order_times(self.fk), [])

    def test_buy_past_cap_not_sent(self):
        res = self.started("15:27:58.500")
        self.gate_and_delay("15:27:58.500", read_lat=60.0)                         # 잔고·예수금 응답 15:29:58.5
        res.tick(self.clk())
        self.assertEqual(sends(self.fk, "kt10000"), [])
        self.assertTrue(all(t < "15:29:50" for t in order_times(self.fk)))

    def test_buy_tick_at_1528_not_sent(self):
        res = self.started("15:28:00")
        self.gate_and_delay("15:28:00")
        res.tick(self.clk())
        self.assertEqual(sends(self.fk, "kt10000"), [])

    def test_trend_past_cap_not_sent(self):
        self.trend_day()
        res = self.started("08:58:00", live=False)
        res.day.mark("trend_sell")
        self.gate_and_delay("08:59:00", read_lat=25.0)                             # 예수금 응답 08:59:51.2
        res.tick(self.clk())
        self.assertEqual(order_times(self.fk), [])


class Boundaries(unittest.TestCase):
    """OrderManager 경계: 평소·거래시간 변경일(11-19, 그날 시각표) 같은 규칙. 결정 시각 = decided()"""

    def om(self, day, times):
        self.clk = FakeClock(f"{day} 09:00:00")
        self.fk = FakeKiwoom(self.clk)
        self.fk.balance_rows = [bal_row("990011", 28, avg=31000, sellable=28)]
        return O.OrderManager(O.Broker(self.fk, allow_orders=True, env="prod"), clock=self.clk, sleep=self.clk.sleep, times=times)

    def days(self):
        base = json.load(open(settings.EXAMPLE, encoding="utf-8"))["times"]
        csat = pd.Timestamp("2026-11-19")
        return [("2026-10-26", base, 0), ("2026-11-19", S.shift_times(base, S.day_hours(csat)), 60)]

    def hm(self, hms, shift):
        return (pd.Timestamp(f"2000-01-01 {hms}") + pd.Timedelta(minutes=shift)).strftime("%H:%M:%S.%f")[:-3]

    def test_caps_follow_day_schedule(self):
        caps = [self.om(day, t).cap for day, t, _ in self.days()]
        self.assertEqual(caps, [{"trend": "08:59:50", "close": "15:29:50"}, {"trend": "09:59:50", "close": "16:29:50"}])

    def test_trend_buy_stop_same_rule(self):
        held = {"990011": {"file_qty": 28, "acct": {"qty": 28, "sellable": 28}}}
        duty = {"990011": O.new_duty("stop", "x 10:00:00", "손절", price=1.0, stop=2.0)}
        for day, t, sh in self.days():
            cases = [  # (결정, 실제 전송 시각, 보내는가)
                ("trend", "08:59:00", "08:59:01.500", True), ("trend", "08:59:00", "08:59:50", False), ("trend", "08:59:01", "08:59:01.500", False),
                ("buy", "15:27:58", "15:28:01.500", True), ("buy", "15:27:58", "15:29:50", False), ("buy", "15:28:00", "15:28:00.500", False),
                ("stop", "15:28:58", "15:29:00.100", True), ("stop", "15:28:58", "15:29:50", False), ("stop", "15:29:00", "15:29:00.100", False)]
            for kind, dec, now, want in cases:
                om = self.om(day, t)
                self.clk.t = pd.Timestamp(f"{day} {self.hm(now, sh)}")
                with om.decided(f"{day} {self.hm(dec, sh)}"):
                    if kind == "trend":
                        om.trend_sells(["990011"], held)
                    elif kind == "buy":
                        om.place_buys(PLAN, "본래")
                    else:
                        om.send_duties(duty, held)
                self.assertEqual(bool(order_times(self.fk)), want, (day, kind, dec, now))
                self.assertIsNone(om.decide_at)

    def test_without_decision_old_rule(self):
        """결정 시각이 없으면(도구·예전 경로) 지금 시각 기준 그대로"""
        om = self.om("2026-10-26", None)
        self.clk.t = pd.Timestamp("2026-10-26 15:28:00.500")
        om.place_buys(PLAN, "본래")
        self.assertEqual(sends(self.fk), [])

    def test_reject_retry_after_window_not_sent(self):
        """결정 15:27:58, 첫 전송 15:27:59.5 거부 -> 1초 뒤(15:28:00.5) 다시 보내기는 지금 시각 기준 = 안 보냄 (새 주문 없음)"""
        om = self.om("2026-10-26", None)
        self.fk.script["kt10000"] = ["reject", "accept"]
        self.clk.t = pd.Timestamp("2026-10-26 15:27:59.500")
        with om.decided("2026-10-26 15:27:58"):
            om.place_buys(PLAN, "본래")
        self.assertEqual([i["status"] for i in om.records], [O.REJECTED])
        self.assertEqual(order_times(self.fk), ["15:27:59.500"])


class ReadWait(unittest.TestCase):
    """4: account 간격을 크게(6초) 잡아도 잇단 예수금 조회가 대기 상한(5초)에 걸리지 않음 -> 상한 = max(5초, 간격 x 2)"""

    def setUp(self):
        self.clk = FakeClock("2026-10-26 08:20:00")
        self.fk = FakeKiwoom(self.clk)
        self.fk.balance_rows = [bal_row("990011", 28, avg=31000, sellable=28)]
        lim = json.loads(json.dumps(LIMITS))
        lim["prod"]["account"] = lim["mock"]["account"] = 6
        C.RateGate.configure(lim, clock=lambda: self.clk().timestamp(), sleep=self.clk.sleep)
        self.addCleanup(C.RateGate.configure, {}, time.time, time.sleep)

    def test_account_6s_no_failure(self):
        for env in ("prod", "mock"):
            b = O.Broker(self.fk, env=env)
            self.assertEqual((b.read_wait("kt00001"), b.read_wait("kt00018"), b.read_wait("ka10075")), (12.0, 12.0, 5.0))
            t0 = self.clk()
            a = b.account()
            b.account()
            self.assertEqual(a["holdings"]["990011"]["qty"], 28)
            self.assertGreaterEqual((self.clk() - t0).total_seconds(), 18.0)        # 6초 간격 3번

    def test_default_unchanged(self):
        C.RateGate.configure(LIMITS, clock=lambda: self.clk().timestamp(), sleep=self.clk.sleep)
        b = O.Broker(self.fk, env="prod")
        self.assertEqual((b.read_wait("kt00001"), b.read_wait("ka10095")), (5.0, 5.0))


class ResidentAccount6(Delay):
    """4 상주 경로: account 6초 설정에서 15:21 매수(손절 감시 잔고 -> 매수 전 잔고·예수금)가 계좌 조회 실패 없이 보냄"""

    def test_buy_with_account_6(self):
        lim = json.loads(json.dumps(LIMITS))
        lim["prod"]["account"] = 6
        res = self.started("15:21:00")
        self.gate_and_delay("15:21:00", limits=lim)
        res.tick(self.clk())
        self.assertEqual(len(sends(self.fk, "kt10000")), 1)
        self.assertNotIn("buy_account_retry", res.day.s)
        self.assertFalse(res.day.s.get("buy_block"))


if __name__ == "__main__":
    unittest.main()
