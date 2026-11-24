import os, sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import testguard; testguard.install()  # noqa: E401,E402,E702  (첫 줄 유지)
"""
11W O: 키움 계좌 TR 유량 변경 (공지 2026-11-09, 11-12 18:00 적용: 국내주식 계좌 TR 초당 5회 -> 1회) 대응 + /status 표시.
대상 계좌 TR 전체 = 공용 키 (env, "account") 1.2초 (실전·모의), 실전 query·TR 이름 키(예전 kt00018 0.5)는 대상에 안 씀, 예전 config 가 못 덮음.
가짜 시계·가짜 클라이언트, 실제 호출 없음.

  python -m unittest backtest_swing/live/test_fix11wo.py -v
"""
import os  # noqa: E402
os.environ["LIVE_CONFIG"] = "example"  # 시험은 로컬 config.json 을 읽지 않음 (config.example.json 만)
import json  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from types import SimpleNamespace  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C  # noqa: E402
import orders as O  # noqa: E402
import settings  # noqa: E402
import telecmd as TC  # noqa: E402

LIMITS = json.load(open(settings.EXAMPLE, encoding="utf-8"))["rate_limits"]


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class GateBase(unittest.TestCase):
    def setUp(self):
        self.clk = Clock()
        self.addCleanup(C.RateGate.configure, {}, time.time, time.sleep)

    def on(self, limits):
        C.RateGate.configure(limits, clock=self.clk, sleep=self.clk.sleep)

    def gap(self, env, a, b):
        """a 를 부른 직후 b 를 부를 때 b 가 기다린 시간 (가짜 시계)"""
        C.RateGate.wait(env, a)
        t0 = self.clk.t
        C.RateGate.wait(env, b)
        return self.clk.t - t0


class AccountGroup(GateBase):
    def test_two_account_trs_back_to_back_prod_and_mock(self):
        self.on(LIMITS)
        for env in ("prod", "mock"):
            for a, b in (("kt00018", "kt00001"), ("kt00001", "kt00018"), ("kt00018", "kt00018"), ("kt00004", "kt00005")):
                self.clk.t += 100
                self.assertGreaterEqual(self.gap(env, a, b), 1.2 - 1e-9, (env, a, b))

    def test_non_account_trs_keep_old_gaps(self):
        self.on(LIMITS)
        self.assertAlmostEqual(self.gap("prod", "ka10095", "ka10081"), 0.25)       # 시세 = query 0.25
        self.clk.t += 100
        self.assertAlmostEqual(self.gap("prod", "ka10075", "ka10076"), 0.25)       # 미체결·체결 (계좌 경로지만 공지 대상 아님)
        self.clk.t += 100
        self.assertAlmostEqual(self.gap("prod", "kt10000", "kt10001"), 0.25)       # 주문 = order 0.25
        self.clk.t += 100
        self.assertAlmostEqual(self.gap("mock", "kt10000", "kt10000"), 1.2)        # 모의 같은 TR
        self.clk.t += 100
        self.assertAlmostEqual(self.gap("mock", "kt10000", "kt10001"), 0.0)        # 모의 다른 TR 은 그대로 대기 없음
        self.clk.t += 100
        self.assertAlmostEqual(self.gap("prod", "kt00018", "ka10095"), 0.0)        # 계좌 묶음과 시세·주문은 서로 안 막음
        self.assertAlmostEqual(self.gap("prod", "kt00001", "kt10000"), 0.0)
        self.assertEqual(C.RateGate.rules("prod", "kt00018"), [(("prod", "account"), 1.2)])
        self.assertEqual(C.RateGate.rules("mock", "kt00018"), [(("mock", "kt00018"), 1.2), (("mock", "account"), 1.2)])

    def test_off_means_no_wait(self):
        self.on({})
        self.assertEqual(self.gap("prod", "kt00018", "kt00001"), 0.0)
        self.assertEqual(C.RateGate.rules("prod", "kt00018"), [])

    def test_broker_balance_then_deposit_spaced(self):
        """Broker.account() = kt00018 + kt00001: 가짜 서버(send_gate 없음) 경로에서도 두 번째가 1.2초 뒤"""
        self.on(LIMITS)
        sent = []

        class Fake:
            def request(s, tr_code, **kw):
                sent.append((tr_code, self.clk.t))
                j = ({"return_code": 0, "prsm_dpst_aset_amt": "1000", "acnt_evlt_remn_indv_tot": []} if tr_code == "kt00018"
                     else {"return_code": 0, "entr": "1", "ord_alow_amt": "1", "d2_entra": "1"})
                return SimpleNamespace(json=lambda: j, headers={})
        b = O.Broker(Fake(), env="prod")
        b.account()
        b.account()
        ts = [t for _, t in sent]
        self.assertEqual([x for x, _ in sent], ["kt00018", "kt00001"] * 2)
        self.assertTrue(all(y - x >= 1.2 - 1e-9 for x, y in zip(ts, ts[1:])), ts)

    def test_real_client_send_gate_path(self):
        """실제 키움 클라이언트(send_gate) 경로: 계좌 TR 두 개가 1.2초 이상, 시세는 0.25"""
        import kiwoom.client as KC
        self.on(LIMITS)
        sent = []
        cl = KC.KiwoomRestClient(settings=SimpleNamespace(base_url="https://fake.test", env="prod"), auth=SimpleNamespace(get_token=lambda **k: "t"))
        cl.session = SimpleNamespace(request=lambda **kw: sent.append((kw.get("headers", {}).get("api-id"), self.clk.t)) or SimpleNamespace(
            status_code=200, ok=True, text="", headers={}, json=lambda: {"return_code": 0}))
        gate = C.RateGate.client_gate("prod", cl.rate_limiter)
        self.assertTrue(gate("kt00018") and gate("kt00001"))
        self.assertAlmostEqual(C.RateGate.last[("prod", "account")] - 1_000_000.0, 1.2)
        self.assertFalse(gate("kt00018", max_wait=0.5))                            # 대기 상한 안에 못 지나가면 보내지 않음 (조회 실패)


class OldConfig(GateBase):
    def load(self, rate_limits):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        ex = json.load(open(settings.EXAMPLE, encoding="utf-8"))
        ex["rate_limits"] = rate_limits
        p = os.path.join(tmp, "config.json")
        json.dump(ex, open(p, "w", encoding="utf-8"))
        return settings.load(path=p)

    def test_old_prod_values_do_not_override_account_group(self):
        """서브 PC 예전 config.json (prod kt00018 0.5·query 0.25, account 없음) -> 깊은 병합으로 account 채움, 대상 TR 은 1.2초"""
        cfg = self.load({"mock": {"same_tr": 1.2}, "prod": {"order": 0.25, "query": 0.25, "kt00018": 0.5}})
        self.assertIn("rate_limits.prod.account", cfg["_filled"])
        self.assertIn("rate_limits.mock.account", cfg["_filled"])
        self.assertEqual(cfg["rate_limits"]["prod"]["kt00018"], 0.5)               # 예전 값은 남지만
        self.on(cfg["rate_limits"])
        self.assertGreaterEqual(self.gap("prod", "kt00018", "kt00018"), 1.2 - 1e-9)  # 쓰이지 않음
        self.clk.t += 100
        self.assertGreaterEqual(self.gap("prod", "kt00018", "kt00001"), 1.2 - 1e-9)
        self.clk.t += 100
        self.assertAlmostEqual(self.gap("prod", "ka10095", "ka10095"), 0.25)

    def test_lower_account_value_cannot_go_below_floor(self):
        cfg = self.load({"mock": {"same_tr": 0.1, "account": 0.2}, "prod": {"query": 0.1, "account": 0.3}})
        self.on(cfg["rate_limits"])
        for env in ("prod", "mock"):
            self.clk.t += 100
            self.assertGreaterEqual(self.gap(env, "kt00001", "kt00018"), 1.2 - 1e-9, env)


def view(day=None, orders=None, buy_allowed=True):
    return {"today": "2026-11-13", "now": "2026-11-13 15:23:10", "heartbeat": "x", "buy_from": "15:21:00", "buy_allowed": buy_allowed,
            "day": {"date": "2026-11-13", **(day or {})}, "orders": orders or [], "positions": {}, "in_review": {}, "proc": {"code": "abc", "env": "prod"}}


FILTER = {"filter_ok": True, "prev_kospi_close": 7412.564, "prev_kospi_ma120": 7009.37}


class StatusText(unittest.TestCase):
    def test_kospi_and_ma120_integer_with_comma(self):
        st = TC.status_text(view({"live": {"filter": FILTER}}))
        self.assertIn("코스피 7,413 / 120일선 7,009", st)
        self.assertNotIn("7009.37", st)
        self.assertEqual((TC.int_comma(None), TC.int_comma("x"), TC.int_comma(float("nan")), TC.int_comma(950.4)), ("-", "x", "-", "950"))

    def test_buy_text_readable(self):
        st = TC.status_text(view())
        self.assertIn("(15:21 매수 판단 전)", st)
        bd = {"time": "15:21:02", "new_buy_ok": True, "reason": "", "buy_block": [], "sent": 3}
        o = [{"date": "2026-11-13", "side": "buy", "stage": "buy", "code": c, "status": s} for c, s in
             (("000001", "ACCEPTED"), ("000002", "NOT_SENT"), ("000002", "ACCEPTED"), ("000003", "ACCEPTED"), ("000004", "REJECTED"))]
        o.append({"date": "2026-11-13", "side": "sell", "stage": "stop", "code": "000009", "status": "ACCEPTED"})
        st = TC.status_text(view({"live": {"filter": FILTER}, "buy_decision": bd}, orders=o))
        self.assertIn("신규 매수 가능 (15:21 매수 3건 접수 · REJECTED 1)", st)
        self.assertNotIn("15:21: -", st)
        st = TC.status_text(view({"buy_decision": bd}))                            # 의도 기록이 없으면 판단 기록의 보낸 수
        self.assertIn("가능 (15:21 매수 3건 보냄)", st)
        st = TC.status_text(view({"buy_decision": {**bd, "sent": 0}}))
        self.assertIn("가능 (15:21 매수 보낸 것 없음)", st)
        st = TC.status_text(view({"buy_decision": {"time": "15:21:00", "new_buy_ok": False, "reason": "시장 필터 미통과"}}))
        self.assertIn("안 함 (15:21 시장 필터 미통과)", st)


if __name__ == "__main__":
    unittest.main()
