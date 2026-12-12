import os, sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import testguard; testguard.install()  # noqa: E401,E402,E702  (첫 줄 유지)
"""
11Y (2026-11-30 KRX 서비스 이용 기간 만료 401 뒤):
1 KRX 401 -> "[KRX 인증 실패] ..." 알림 하루 한 번 (공식 시세·재확인·기준가 대조·월별 종목 목록·장중 재수집), 시간 초과·5xx·키움 401 은 아님.
2 절대 상한(08:59:50·15:29:50)은 times 설정이 아니라 거래소 시각표 (krx 정규장 개장·마감, 거래시간 변경일 포함).
3 /status 휴장일 신규 매수 줄 = "휴장일".
가짜 객체만 (실제 KRX·키움·텔레그램 호출 없음).

  python -m unittest backtest_swing/live/test_fix11y.py -v
"""
import os  # noqa: E402
os.environ["LIVE_CONFIG"] = "example"  # 시험은 로컬 config.json 을 읽지 않음 (config.example.json 만)
import json  # noqa: E402
import unittest  # noqa: E402

import pandas as pd  # noqa: E402
import requests  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_codex import Base, bal_row  # noqa: E402
from test_orders import PLAN, FakeClock, FakeKiwoom  # noqa: E402
import common as C  # noqa: E402
import orders as O  # noqa: E402
import settings  # noqa: E402
import state as S  # noqa: E402
import telecmd as TC  # noqa: E402

URL = "https://data-dbg.krx.co.kr/svc/apis/sto/stk_bydd_trd?basDd=20261127"
E401 = f"HTTPError('401 Client Error: Unauthorized for url: {URL}')"           # 11-30 서브 PC 로그 그대로


def http_error(status, url=URL):
    r = requests.Response()
    r.status_code, r.url, r.reason = status, url, "Unauthorized" if status == 401 else "x"
    return requests.HTTPError(f"{status} Client Error: {r.reason} for url: {url}", response=r)


ORDER_TRS = ("kt10000", "kt10001", "kt10003")


def order_times(fk):
    return [t for t, x, _ in fk.calls if x in ORDER_TRS]


class Detect(unittest.TestCase):
    def test_401_vs_others(self):
        yes = [http_error(401), E401,
               "RuntimeError(\"종목 목록 갱신 실패 (모델은 설치됨): HTTPError('401 Client Error: Unauthorized for url: "
               "https://data-dbg.krx.co.kr/svc/apis/sto/stk_isu_base_info?basDd=20261126')\")"]
        no = [None, "", http_error(500), http_error(403),
              "ReadTimeout(ReadTimeoutError(\"HTTPSConnectionPool(host='data-dbg.krx.co.kr', port=443): Read timed out. (read timeout=30)\"))",
              requests.ConnectionError("HTTPSConnectionPool(host='data-dbg.krx.co.kr', port=443): Max retries exceeded"),
              http_error(401, "https://mockapi.kiwoom.com/api/dostk/acnt"), "HTTP 401 for https://api.kiwoom.com/oauth2/token",
              "sto/stk_bydd_trd 20261401 응답 0건 (krx.co.kr)"]
        for e in yes:
            self.assertTrue(C.krx_auth_failed(e), e)
        for e in no:
            self.assertFalse(C.krx_auth_failed(e), e)


class AuthAlert(Base):
    def krx_alerts(self):
        return [a for a in self.alerts if a.startswith("[KRX 인증 실패]")]

    def test_once_per_day_and_restart(self):
        self.clk.t = pd.Timestamp("2026-11-30 07:00:09")
        res = self.resident()
        self.assertTrue(res.krx_auth_check(E401, "일봉 반영"))
        self.assertFalse(res.krx_auth_check(http_error(401), "아침 기준가 KRX 대조 08:20"))
        self.assertFalse(self.resident().krx_auth_check(E401, "월별"))           # 재시작해도 그날은 한 번
        self.assertEqual(len(self.krx_alerts()), 1)
        a = self.krx_alerts()[0]
        self.assertIn("인증키 2027-10-19, 서비스 7개 2027-11-29 만료", a)
        self.assertIn("openapi.krx.co.kr 서비스 이용에서 재신청", a)
        self.assertIn("07:00 일봉 반영", a)
        self.clk.t = pd.Timestamp("2026-12-01 07:00:09")
        self.assertTrue(res.krx_auth_check(E401, "일봉 반영"))                    # 다음 날 다시
        self.assertEqual(len(self.krx_alerts()), 2)

    def test_other_errors_no_auth_alert(self):
        res = self.resident()
        for e in ("ReadTimeout('krx.co.kr read timed out')", http_error(503), "HTTP 401 for https://mockapi.kiwoom.com/api/dostk/acnt"):
            self.assertFalse(res.krx_auth_check(e, "x"))
        self.assertEqual(self.krx_alerts(), [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "krx_auth_alert.json")))

    def test_official_retry_401(self):
        """공식 시세 재확인 스레드 결과가 401 -> 인증 알림 (예전: 그날 상태 오류만, 알림 없음). 시간 초과는 그대로 오류만"""
        res = self.started("08:05:00", live=False)
        res.apply_official({"time": "08:05:00", "error": "ReadTimeout('data-dbg.krx.co.kr read timed out')", "done": "08:05:30"})
        self.assertEqual(self.krx_alerts(), [])
        res.apply_official({"time": "08:07:00", "error": E401, "done": "08:07:01"})
        self.assertEqual(len(self.krx_alerts()), 1)
        self.assertIn("공식 시세 재확인", self.krx_alerts()[0])

    def test_data_step_fail_401(self):
        """07:00 일봉 반영 실패(daily.update 401) -> [일봉 반영 실패] + [KRX 인증 실패] (11-30)"""
        res = self.started("07:00:09", live=False)
        res.prep_uni = None
        res.prep_result = {"data": {"daily_update": "fail", "error": E401}, "error": "준비 실패 시험"}
        res.next_prep_try = None
        res.apply_prep()
        self.assertTrue(any(a.startswith("[일봉 반영 실패]") for a in self.alerts))
        self.assertEqual(len(self.krx_alerts()), 1)

    def test_base_probe_401(self):
        """08:20 아침 기준가 측정의 지난 날 KRX 대조가 401 -> 인증 알림 (측정 실패는 원래대로 로그만)"""
        R = self.R
        res = self.resident()
        self.clk.t = pd.Timestamp("2026-11-30 08:20:07")
        saved = (R.Q.snapshot, R.base_probe_compare)
        self.addCleanup(lambda: (setattr(R.Q, "snapshot", saved[0]), setattr(R, "base_probe_compare", saved[1])))
        R.Q.snapshot = lambda caller, codes, **k: (pd.DataFrame({"stk_cd": ["005930"], "base_pric": ["1000"]}), None,
                                                   {"returned": 1, "codes": 1, "seconds": 0.1})

        def boom(pdir, day):
            raise http_error(401)
        R.base_probe_compare = boom
        res._base_probe(pd.Timestamp("2026-11-30"), R.BASE_PROBE_KRX)
        self.assertEqual(len(self.krx_alerts()), 1)
        self.assertIn("아침 기준가 KRX 대조 08:20", self.krx_alerts()[0])


class ExchangeCap(unittest.TestCase):
    """절대 상한 = 거래소 시각표 (설정 times 와 무관)"""

    def om(self, day, times, hms="09:00:00"):
        self.clk = FakeClock(f"{day} {hms}")
        self.fk = FakeKiwoom(self.clk)
        self.fk.balance_rows = [bal_row("990012", 28, avg=31000, sellable=28)]
        return O.OrderManager(O.Broker(self.fk, allow_orders=True, env="prod"), clock=self.clk, sleep=self.clk.sleep, times=times)

    def base(self):
        return json.load(open(settings.EXAMPLE, encoding="utf-8"))["times"]

    def test_cap_ignores_times(self):
        t = {**self.base(), "stop_from": "09:05:00", "stop_send_until": "15:29:30", "trend_sell_until": "08:58:00"}
        self.assertEqual(self.om("2026-10-26", t).cap, {"trend": "08:59:50", "close": "15:29:50"})
        # 거래시간 변경일: 설정을 그날 시각표로 밀지 않아도 상한은 거래소 시각 (10:00 개장·16:30 마감)
        self.assertEqual(self.om("2026-11-19", self.base()).cap, {"trend": "09:59:50", "close": "16:29:50"})

    def test_cap_follows_clock_day(self):
        om = self.om("2026-11-18", self.base())
        self.assertEqual(om.cap["close"], "15:29:50")
        self.clk.t = pd.Timestamp("2026-11-19 09:00:00")
        self.assertEqual(om.cap["close"], "16:29:50")

    def test_config_cannot_push_cap_past_close(self):
        """stop_send_until 15:29:30 이면 예전 상한 = 15:30:20 (장 마감 뒤). 15:29:20 결정 회차의 전송이 15:30:00 으로 밀리면 안 보냄"""
        t = {**self.base(), "stop_send_until": "15:29:30"}
        held = {"990012": {"file_qty": 28, "acct": {"qty": 28, "sellable": 28}}}
        duty = {"990012": O.new_duty("stop", "x 10:00:00", "손절", price=1.0, stop=2.0)}
        for now, want in (("15:29:45.000", True), ("15:30:00.000", False)):
            om = self.om("2026-10-26", t)
            self.clk.t = pd.Timestamp(f"2026-10-26 {now}")
            with om.decided("2026-10-26 15:29:20"):
                om.send_duties(duty, held)
            self.assertEqual(bool(order_times(self.fk)), want, now)

    def test_buy_cap_with_config_shift(self):
        """no_new_order_after 를 15:29:30 으로 늦춰도 매수 상한 15:29:50 (장 마감 동시호가 끝 10초 전)"""
        t = {**self.base(), "no_new_order_after": "15:29:30", "stop_send_until": "15:29:30"}
        for now, want in (("15:29:49.000", True), ("15:29:55.000", False)):
            om = self.om("2026-10-26", t)
            self.clk.t = pd.Timestamp(f"2026-10-26 {now}")
            with om.decided("2026-10-26 15:29:00"):
                om.place_buys(PLAN, "본래")
            self.assertEqual(bool(order_times(self.fk)), want, now)


class StatusHoliday(Base):
    def test_holiday_buy_line(self):
        self.clk.t = pd.Timestamp("2026-11-28 10:00:00")                           # 토요일
        res = self.resident()
        res.day = self.R.new_day(self.clk(), clock=self.clk)
        res.day.mark("holiday", {"weekday": 5})
        st = TC.status_text(res.query_view())
        self.assertIn("신규 매수 휴장일", st)
        self.assertNotIn("준비 확인 전 또는 장애로", st)

    def test_holiday_before_day_start(self):
        """하루 상태가 없는 휴장일 06:30 (달력으로 판단)"""
        self.clk.t = pd.Timestamp("2026-12-31 06:30:00")                           # 연말 휴장일 (krx_holidays.json)
        st = TC.status_text(self.resident().query_view())
        self.assertIn("신규 매수 휴장일", st)
        self.assertIn("휴장일 · 상주 설정", st)

    def test_trading_day_unchanged(self):
        self.clk.t = pd.Timestamp("2026-11-30 06:50:00")
        st = TC.status_text(self.resident().query_view())
        self.assertIn("준비 확인 전 또는 장애로 매수 안 함", st)
        self.assertIn("하루 시작 전 · 상주 설정", st)


if __name__ == "__main__":
    unittest.main()
