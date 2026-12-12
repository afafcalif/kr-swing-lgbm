import os, sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import testguard; testguard.install()  # noqa: E401,E402,E702  (첫 줄 유지)
"""
11Z (공식 시세 대체 도입 순서 ①, 동작 변화 없음):
A 07:00 일봉 반영에서 KRX 요청이 실패(401 등)해도 일봉 반영 전체를 실패시키지 않고 그날을 '공식 시세 기다리는 날'로 (키움 행 보관)
  -> 공식 시세 재확인이 평소처럼 돌아 재신청·복구 뒤 마감 전에 스스로 반영 (2026-11-30: 401 -> 일봉 반영 실패 -> 재확인 안 돎 -> 하루 매수 없음).
B 장 마감 후 계산이 받은 15:30 까지 1분봉 합계를 data/close_1530/{날짜}.parquet 로 저장, 다음 날 공식 시세가 들어오면 종목별 비교 기록.
C official_fallback 설정 (기본 끔, 켜도 동작 없음).
가짜 객체만 (실제 KRX·키움·텔레그램 호출 없음, 저장소 data/·logs/ 안 씀).

  python -m unittest backtest_swing/live/test_fix11z.py -v
"""
import os  # noqa: E402
os.environ["LIVE_CONFIG"] = "example"  # 시험은 로컬 config.json 을 읽지 않음 (config.example.json 만)
import json  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402

import pandas as pd  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_codex import Base, jl  # noqa: E402
from test_fetchfill import CODES, D, Env, official, price  # noqa: E402
from test_fix11y import http_error  # noqa: E402
from test_mock1 import AfterCloseBase  # noqa: E402
import common as C  # noqa: E402
import settings  # noqa: E402

D7 = D[7]                    # 2026-10-29 = 07:00 에 KRX 401 인 날


class KrxDown(Env):
    """Env: 공식 시세 캐시에 D5·D6 은 있고 D7 은 없음. load_range 는 처음엔 401, 복구 뒤엔 정상"""

    def setUp(self):
        super().setUp()
        cache = self.krx.CACHE_DIR
        for d in D[5:7]:
            official([d]).to_parquet(os.path.join(cache, f"{d:%Y%m%d}.parquet"), index=False)
        os.remove(os.path.join(cache, f"{D7:%Y%m%d}.parquet"))
        self.normal = self.krx.load_range
        self.down()

    def down(self):
        def boom(a, b):
            raise http_error(401)
        self.krx.load_range = boom
        self.krx.fetch_day = lambda day: boom(day, day)                          # 공식 시세 재확인(_official_job)도 401

    def up(self):
        """KRX 복구: D7 공식 시세가 받아지고 캐시에 남음 (krx_official.load_range 가 하는 일)"""
        official([D7]).to_parquet(os.path.join(self.krx.CACHE_DIR, f"{D7:%Y%m%d}.parquet"), index=False)
        self.krx.load_range = self.normal
        self.krx.fetch_day = lambda day: official([pd.Timestamp(day)])


class DailyKrxDown(KrxDown):
    def test_401_keeps_kiwoom_rows_as_waiting_day(self):
        """<커밋>: daily.update 가 HTTPError 401 로 통째로 실패. 고친 뒤: 캐시에 있는 날까지 반영, D7 은 보관 행 + official_missing_dates"""
        self.daily.update()
        u = self.u()
        self.assertEqual(u["official_missing_dates"], ["2026-10-29"])
        self.assertIn("401", u["official_error"])
        self.assertEqual(self.adj().timestamp.max(), D[6])                           # 공식 시세 없는 날은 붙이지 않음 (예전 규칙 그대로)
        self.assertTrue(self.daily.has_pending())
        pa = pd.read_parquet(os.path.join(self.ad, "pending_adj.parquet"))
        self.assertEqual(sorted(pa.code.unique()), CODES)
        self.up()
        r = self.daily.reapply_official()
        self.assertTrue(r["ok"], r)
        u = self.u()
        self.assertEqual((u["official_missing_dates"], u["official_error"]), ([], None))
        self.assertIn("401", u["official_error_resolved"])
        a = self.adj()
        self.assertEqual(sorted(a[a.code == "000001"].timestamp), D[5:])

    def test_cached_days_complete_no_waiting(self):
        """요청이 실패해도 필요한 날이 모두 캐시에 있으면 기다리는 날 없음 (오류만 기록)"""
        official([D7]).to_parquet(os.path.join(self.krx.CACHE_DIR, f"{D7:%Y%m%d}.parquet"), index=False)
        self.daily.update()
        u = self.u()
        self.assertEqual(u["official_missing_dates"], [])
        self.assertIn("401", u["official_error"])
        self.assertEqual(self.adj().timestamp.max(), D7)


class FakePool:
    def amt20(self, day):
        return {}

    def close(self):
        pass

    shutdown = close


class ResidentKrxDown(Base):
    """11-30 재현: 07:00 KRX 401 -> 10:00 KRX 정상 -> 그날 매수 가능 (<커밋>: 일봉 반영 실패 -> 재확인 안 돎 -> 하루 매수 없음)"""

    def setUp(self):
        super().setUp()

        class Fx(KrxDown):
            def runTest(self):
                pass
        self.fx = Fx()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        R = self.R
        import run_day as RD
        saved = (RD.prepare, R.E.frozen_check)
        self.addCleanup(lambda: (setattr(RD, "prepare", saved[0]), setattr(R.E, "frozen_check", saved[1])))
        RD.prepare = self.fake_prepare
        R.E.frozen_check = lambda: {"ok": True}

    def fake_prepare(self, day, codes=None):
        u = jl(C.data_file("update.json", self.fx.ad))
        last = u["dates"][-1]
        up = last == "2026-10-29" and not u["official_missing_dates"]
        pinfo = {"model": {"check": {"ok": True}}, "ledger_as_of": "2026-10-23", "ledger_version": 3,
                 "data": {"daily_up_to_date": up, "data_version": u["data_version"], "prev_trading_day": "2026-10-29",
                          "official_missing_dates": u["official_missing_dates"], "expected_prev_trading_day": "2026-10-29", "data_last_date": last}}
        return FakePool(), [], [], {}, {"strategy": [], "full": []}, pinfo

    def prep(self, res, reason):
        res.request_prep(reason)
        res.prep_thread.join(30)
        res.apply_prep()

    def test_0700_401_then_1000_ok_buys_allowed(self):
        res = self.started("07:00:09", live=False)
        res.request_prep = type(res).request_prep.__get__(res)                    # 시험 기반은 준비를 막아 둠 -> 진짜 준비 스레드
        res.judge_work = lambda day, out: None
        res.ctx, res.prep_ok = {}, False
        self.prep(res, "하루 시작")
        d = res.day
        self.assertEqual(d.status("data"), "SUCCEEDED")                           # 예전: FAILED (일봉 반영 실패)
        self.assertEqual(d.s["steps"]["data"]["official_missing_dates"], ["2026-10-29"])
        self.assertFalse(res.ctx["buy_allowed"])                                  # 공식 시세 반영 전에는 매수 안 함 (그대로)
        self.assertEqual(len([a for a in self.alerts if a.startswith("[KRX 인증 실패]")]), 1)
        self.assertFalse(any(a.startswith("[일봉 반영 실패]") for a in self.alerts))
        self.clk.at("08:05:00")
        res.retry_official()                                                      # 아직 401 -> 오류 기록, 매수 안 함
        res.redo_thread.join(30)
        res.retry_official()
        self.assertIn("401", d.s["official_retries"][-1]["error"])
        self.fx.up()                                                              # 재신청 뒤 KRX 정상
        self.clk.at("10:00:00")
        res.retry_official()
        self.assertIsNotNone(res.redo_thread)                                     # 예전: 기다리는 날이 기록되지 않아 재확인 안 돎
        res.redo_thread.join(30)
        res.retry_official()                                                      # 결과 반영 -> 보관 행 보정 -> 다시 적재 요청
        self.assertTrue(d.s["official_reapply"][-1]["ok"])
        res.prep_thread.join(30)
        res.apply_prep()
        self.assertTrue(res.ctx["buy_allowed"])
        self.assertEqual(res.ctx["prep"]["data"]["data_last_date"], "2026-10-29")
        self.assertEqual(len([a for a in self.alerts if a.startswith("[KRX 인증 실패]")]), 1)   # 하루 한 번 그대로


class CloseBars(Env):
    """1분봉 합계 저장 + 다음 날 공식 시세와 비교 (기록만)"""

    def bars(self):
        cv = {c: {"open": price(c), "high": price(c), "low": price(c), "close": price(c), "volume": 100.0, "amount": 100.0 * price(c),
                  "last_ts": "20261029153000"} for c in CODES[:5]}
        cv["000002"]["high"] += 10                                                # 고가 다름
        cv["000003"]["amount"] = 1_234_567.0 * 1.02                               # 거래대금 2% 큼
        cv["999999"] = dict(cv["000001"])                                         # 공식 시세에 없는 종목
        cv["000006"] = None                                                       # 1분봉 없음 -> 저장 안 함 (공식에만)
        return cv

    def test_save_then_compare_on_next_update(self):
        r = self.daily.save_close_bars(D7, self.bars())
        bd = os.path.join(self.tmp, "close_1530")                                 # APPEND_DIR 옆 (운영 data/close_1530)
        self.assertEqual(r, {"file": "20261029.parquet", "stocks": 6})
        b = pd.read_parquet(os.path.join(bd, "20261029.parquet"))
        self.assertEqual(list(b.columns), ["code", "open", "high", "low", "close", "volume", "amount", "last_ts"])
        self.daily.update()
        s = json.load(open(os.path.join(bd, "20261029_vs_official.json"), encoding="utf-8"))
        self.assertEqual((s["bars"], s["both"], s["hlc_all_eq"], s["high_eq"], s["close_eq"], s["volume_eq"]), (6, 5, 4, 4, 5, 5))
        self.assertEqual((s["bars_only"], sorted(s["official_only"])), (["999999"], ["000006", "000007"]))
        self.assertEqual([x["code"] for x in s["hlc_diff"]], ["000002"])
        m = pd.read_parquet(os.path.join(bd, "20261029_vs_official.parquet")).set_index("code")
        self.assertAlmostEqual(m.loc["000003", "amount_err"], 0.02, places=9)
        self.assertAlmostEqual(m.loc["000001", "amount_err"], 100.0 * 1000 / 1_234_567 - 1, places=9)
        self.assertEqual(s["amount_err"]["n"], 5)
        self.assertEqual(self.u()["close_bars_compare"]["2026-10-29"]["hlc_all_eq"], 4)
        mt = os.path.getmtime(os.path.join(bd, "20261029_vs_official.json"))
        self.daily.update()                                                       # 이미 비교한 날은 다시 안 함
        self.assertEqual(os.path.getmtime(os.path.join(bd, "20261029_vs_official.json")), mt)
        self.assertEqual(self.u()["close_bars_compare"], {})

    def test_compare_failure_does_not_fail_update(self):
        bd = os.path.join(self.tmp, "close_1530")
        os.makedirs(bd)
        open(os.path.join(bd, "20261029.parquet"), "w").write("깨진 파일")
        self.daily.update()
        self.assertIn("error", self.u()["close_bars_compare"])
        self.assertEqual(self.adj().timestamp.max(), D7)


class CloseCalcSaves(AfterCloseBase):
    def test_close_calc_writes_bars_file(self):
        import daily
        res = self.day_with_snapshot("15:33:00")
        out = res.close_calc(res.make_close_job())
        self.assertEqual(out["bars_saved"], {"file": "20261026.parquet", "stocks": len(self.cv)})
        p = os.path.join(daily.close_bars_dir(), "20261026.parquet")
        self.assertTrue(p.startswith(self.tmp))                                   # 시험 임시 폴더 (저장소 data/ 아님)
        b = pd.read_parquet(p).set_index("code")
        for c, v in self.cv.items():
            self.assertEqual((b.loc[c, "close"], b.loc[c, "amount"]), (v["close"], v["amount"]))


class Config(unittest.TestCase):
    def test_official_fallback_default_off_and_filled_for_old_config(self):
        ex = json.load(open(settings.EXAMPLE, encoding="utf-8"))
        self.assertIs(ex["official_fallback"], False)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        old = {k: v for k, v in ex.items() if k not in ("official_fallback", "rate_limits", "commission", "backup")}
        p = os.path.join(tmp, "config.json")
        json.dump(old, open(p, "w", encoding="utf-8"))
        saved = os.environ.pop("LIVE_CONFIG")
        try:
            cfg = settings.load(path=p)
        finally:
            os.environ["LIVE_CONFIG"] = saved
        self.assertIs(cfg["official_fallback"], False)
        self.assertIn("official_fallback", cfg["_filled"])


class Backup(unittest.TestCase):
    def test_close_1530_mirrored(self):
        import backup as B
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        for rel in ("data/close_1530/20261029.parquet", "data/close_1530/20261029_vs_official.json", "data/daily_ext/005930.parquet"):
            p = os.path.join(tmp, *rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "wb").write(b"x")
        files = B.Backup(os.path.join(tmp, "share"), root=tmp, state_dir=os.path.join(tmp, "logs", "exec", "state")).mirror_files()
        self.assertIn("data/close_1530/20261029.parquet", files)
        self.assertIn("data/close_1530/20261029_vs_official.json", files)
        self.assertNotIn("data/daily_ext/005930.parquet", files)


if __name__ == "__main__":
    unittest.main()
