import datetime as dt
import unittest
from unittest import mock

import pandas as pd

from portfolio_stage import data as D

SESSION = dt.date(2026, 12, 16)


def _df(last=dt.date(2026, 12, 15)):
    idx = pd.to_datetime([last - dt.timedelta(days=1), last])
    return pd.DataFrame({"Open": [1.0, 2.0], "High": [1.5, 2.5], "Low": [0.9, 1.9], "Close": [1.2, 2.2],
                         "Volume": [100.0, 200.0]}, index=idx)


def _quote(**kw):
    ts = int(dt.datetime(2026, 12, 16, 16, 0, tzinfo=D.ET).timestamp())
    q = {"marketState": "POST", "regularMarketTime": ts, "regularMarketPrice": 10.5, "regularMarketOpen": 10.0,
         "regularMarketDayHigh": 11.0, "regularMarketDayLow": 9.5, "regularMarketVolume": 12345}
    q.update(kw)
    return q


class BarFromQuote(unittest.TestCase):
    def test_appends_bar(self):
        out = D.bar_from_quote(_df(), _quote(), SESSION)
        self.assertEqual(len(out), 3)
        self.assertEqual(out.index[-1], pd.Timestamp(SESSION))
        self.assertIsNone(out.index.tz)
        self.assertEqual(list(out.columns), list(_df().columns))
        self.assertEqual(out.iloc[-1].to_dict(), {"Open": 10.0, "High": 11.0, "Low": 9.5, "Close": 10.5,
                                                  "Volume": 12345.0})

    def test_fallbacks_and_subset_columns(self):
        q = _quote()
        for k in ("regularMarketOpen", "regularMarketDayHigh", "regularMarketDayLow", "regularMarketVolume"):
            del q[k]
        out = D.bar_from_quote(_df(), q, SESSION)
        self.assertEqual(out.iloc[-1].to_dict(), {"Open": 10.5, "High": 10.5, "Low": 10.5, "Close": 10.5,
                                                  "Volume": 0.0})
        out = D.bar_from_quote(_df()[["Close"]], _quote(), SESSION)
        self.assertEqual(list(out.columns), ["Close"])
        self.assertEqual(out["Close"].iloc[-1], 10.5)

    def test_malformed_ohl_made_consistent(self):
        q = _quote(regularMarketOpen=0, regularMarketDayHigh=10.2, regularMarketDayLow=0)
        r = D.bar_from_quote(_df(), q, SESSION).iloc[-1]
        self.assertEqual(r["Open"], r["Close"])
        self.assertGreaterEqual(r["High"], max(r["Open"], r["Close"]))
        self.assertLessEqual(r["Low"], min(r["Open"], r["Close"]))
        self.assertEqual((r["Open"], r["High"], r["Low"]), (10.5, 10.5, 10.5))
        out = D.bar_from_quote(_df()[["Close", "High"]], q, SESSION)
        self.assertEqual(out.iloc[-1].to_dict(), {"Close": 10.5, "High": 10.5})

    def test_none_cases(self):
        old = int(dt.datetime(2026, 12, 15, 16, 0, tzinfo=D.ET).timestamp())
        self.assertIsNone(D.bar_from_quote(_df(), _quote(regularMarketTime=old), SESSION))
        self.assertIsNone(D.bar_from_quote(_df(), _quote(marketState="REGULAR"), SESSION))
        self.assertIsNone(D.bar_from_quote(_df(), _quote(marketState="PRE"), SESSION))
        self.assertIsNone(D.bar_from_quote(_df(SESSION), _quote(), SESSION))
        self.assertIsNone(D.bar_from_quote(_df(), _quote(regularMarketPrice=None), SESSION))
        self.assertIsNone(D.bar_from_quote(_df(), _quote(regularMarketPrice=0), SESSION))
        self.assertIsNone(D.bar_from_quote(_df(), None, SESSION))
        self.assertIsNone(D.bar_from_quote(None, _quote(), SESSION))


class FetchQuotesFields(unittest.TestCase):
    def _fields(self, **kw):
        import premarket_scanner as PS
        calls = []

        class FakeData:
            def get_raw_json(self, url, params=None):
                calls.append(params)
                return {"quoteResponse": {"result": [{"symbol": "AAA"}]}}
        with mock.patch("yfinance.data.YfData", FakeData), mock.patch.object(PS.yf_utils, "_setup_cache"):
            out, err = D.fetch_quotes(["aaa"], **kw)
        self.assertIsNone(err)
        self.assertIn("AAA", out)
        return calls[0]["fields"], PS.QUOTE_FIELDS

    def test_default_unchanged(self):
        fields, base = self._fields()
        self.assertEqual(fields, base)

    def test_extra_fields_appended(self):
        fields, base = self._fields(extra_fields="regularMarketOpen,regularMarketVolume")
        self.assertEqual(fields, base + ",regularMarketOpen,regularMarketVolume")


if __name__ == "__main__":
    unittest.main()
