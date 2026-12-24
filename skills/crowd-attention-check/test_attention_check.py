import contextlib
import datetime as dt
import http.client
import io
import json
import os
import tempfile
import unittest
import urllib.parse
from unittest import mock

import attention_check as ac

# Seven days that end the day before yesterday, as a delayed feed would.
END = dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=2)
DAYS = [(END - dt.timedelta(days=6 - i)).isoformat() for i in range(7)]


def series(values):
    return [{"date": d, "value": v} for d, v in zip(DAYS, values)]


MENTIONS = series([100, 110, 90, 105, 300, 95, 100])
MOOD = series([50, 60, 40, 55, 20, None, 70])


def trade(day, pnl, clock="12:00:00Z"):
    return {"entry_time": f"{day}T{clock}", "pnl": pnl}


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def fake_open(requests):
    def opener(request, timeout):
        requests.append(request)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
        rows = MENTIONS if query["kind"] == ["mentions"] else MOOD
        body = {"success": True, "data": {"days": 7, "series": rows}, "meta": None}
        return Reply(json.dumps(body).encode())

    return opener


class SpikeTest(unittest.TestCase):
    def test_only_the_loud_day_is_a_spike(self):
        flags = ac.spike_days(ac.by_date(MENTIONS))
        self.assertEqual([d for d in DAYS if flags[d]], [DAYS[4]])

    def test_day_without_mentions_is_a_zero(self):
        flags = ac.spike_days(ac.by_date(series([100, 0, 90, 105, 300, 95, 100])))
        self.assertFalse(flags[DAYS[1]])
        self.assertTrue(flags[DAYS[4]])

    def test_too_few_days_means_no_verdict(self):
        flags = ac.spike_days(ac.by_date(series([100, 110, 90, 105, 300])))
        self.assertEqual(set(flags.values()), {None})

    def test_quiet_weekend_does_not_make_a_weekday_a_spike(self):
        # Every alignment of the weekend inside the window.
        for shift in range(7):
            values = [1000] * 7
            values[shift] = values[(shift + 1) % 7] = 300
            flags = ac.spike_days(ac.by_date(series(values)))
            self.assertEqual(set(flags.values()), {False}, shift)


class CheckTest(unittest.TestCase):
    def check(self, trades):
        return ac.check(trades, ac.by_date(MENTIONS), ac.by_date(MOOD, 100, True))

    def test_trades_are_split_by_spike_day(self):
        report = self.check([trade(DAYS[4], -2), trade(DAYS[4], -1), trade(DAYS[0], 3)])
        self.assertEqual(report["spike"], {"trades": 2, "losses": 2, "pnl": -3.0})
        self.assertEqual(report["other"], {"trades": 1, "losses": 0, "pnl": 3.0})

    def test_trades_outside_the_data_are_counted_apart(self):
        early = (END - dt.timedelta(days=30)).isoformat()
        late = (END + dt.timedelta(days=1)).isoformat()
        report = self.check([trade(early, -1), trade(late, -1), trade(DAYS[0], 1)])
        self.assertEqual((report["before"], report["after"]), (1, 1))
        self.assertEqual(len(report["checked"]), 1)

    def test_null_mood_is_left_out_of_the_average(self):
        report = self.check([trade(DAYS[4], -1), trade(DAYS[5], -1)])
        self.assertEqual(report["mood_losing"], (20.0, 1))
        self.assertIn("mood unknown", ac.render(report, "bitcoin"))

    def test_longest_losing_run_is_read_in_time_order(self):
        report = self.check(
            [trade(DAYS[4], -1), trade(DAYS[0], 2), trade(DAYS[3], -1), trade(DAYS[6], 1)]
        )
        self.assertEqual(report["run"], {"length": 2, "on_spike": 1})

    def test_day_is_taken_in_utc(self):
        def day(value):
            return ac.utc_time(value).date().isoformat()

        self.assertEqual(day("2026-12-18T01:30:00+03:00"), "2026-12-17")
        self.assertEqual(day("2026-12-18"), "2026-12-18")
        self.assertEqual(day(1797552000), "2026-12-18")
        self.assertEqual(day("1797552000000"), "2026-12-18")

    def test_same_day_trades_are_ordered_by_time_not_by_text(self):
        report = self.check(
            [
                trade(DAYS[0], 1, "09:00:00+03:00"),  # 06:00 UTC
                trade(DAYS[0], -1, "08:00:00Z"),
                trade(DAYS[0], -2, "07:00:00Z"),
            ]
        )
        self.assertEqual([row["pnl"] for row in report["checked"]], [1.0, -2.0, -1.0])

    def test_pnl_that_is_not_a_number_is_refused(self):
        with self.assertRaises(SystemExit):
            self.check([trade(DAYS[0], "nan")])


class CommandTest(unittest.TestCase):
    def run_main(self, rows, env, suffix=".csv"):
        requests, out, err = [], io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "trades" + suffix)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(rows)
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                ac.OPENER, "open", fake_open(requests)
            ), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = ac.main([path, "--coin", "bitcoin"])
        return code, out.getvalue(), err.getvalue(), requests

    def test_asks_for_seven_days_and_prints_the_report(self):
        rows = f"entry_time,pnl\n{DAYS[4]}T10:00:00Z,-1.5\n"
        code, out, _, requests = self.run_main(rows, {"ASSETFEED_API_KEY": "test-key"})
        self.assertEqual(code, 0)
        self.assertEqual(len(requests), 2)
        for request in requests:
            url = urllib.parse.urlsplit(request.full_url)
            self.assertEqual(url.netloc + url.path, "api.assetfeed.com/api/v2/get_chart_data")
            query = urllib.parse.parse_qs(url.query)
            self.assertEqual(query["days"], ["7"])
            self.assertEqual(query["class"], ["crypto"])
            self.assertEqual(query["identifier"], ["bitcoin"])
            self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
        self.assertIn(f"{DAYS[0]} to {DAYS[6]}", out)
        self.assertIn("attention spike", out)
        self.assertNotIn("test-key", out)

    def test_reads_json_too(self):
        rows = json.dumps([trade(DAYS[0], 1)])
        code, out, _, _ = self.run_main(rows, {"ASSETFEED_API_KEY": "k"}, ".json")
        self.assertEqual(code, 0)
        self.assertIn("1 of 1 trades", out)

    def test_missing_key_stops_before_any_request(self):
        code, _, err, requests = self.run_main("entry_time,pnl\n", {})
        self.assertEqual((code, requests), (1, []))
        self.assertIn("ASSETFEED_API_KEY", err)

    def test_bad_trade_file_is_explained(self):
        code, _, err, _ = self.run_main("time,profit\n1,2\n", {"ASSETFEED_API_KEY": "k"})
        self.assertEqual(code, 1)
        self.assertIn("entry_time", err)


class BadReplyTest(unittest.TestCase):
    def fetch(self, reply, kind="index"):
        with mock.patch.object(ac.OPENER, "open", lambda request, timeout: reply):
            return ac.fetch("btc", kind, "k")

    def body(self, payload):
        return Reply(json.dumps(payload).encode())

    def test_a_cut_off_or_dropped_reply_is_explained(self):
        for error in (http.client.IncompleteRead(b"{"), ConnectionResetError("reset")):
            reply = Reply(b"")
            reply.read = mock.Mock(side_effect=error)
            with self.assertRaisesRegex(SystemExit, "Could not read index"):
                self.fetch(reply)

    def test_a_reply_of_the_wrong_shape_is_explained(self):
        for payload in ([], {"success": True}, {"success": True, "data": {"series": [None]}}):
            with self.assertRaisesRegex(SystemExit, "Unexpected"):
                self.fetch(self.body(payload))

    def test_a_value_that_is_not_a_usable_number_is_refused(self):
        for value in ("12", -1, 101, float("nan"), float("inf"), True):
            payload = {"success": True, "data": {"series": [{"date": DAYS[0], "value": value}]}}
            with self.assertRaisesRegex(SystemExit, "Unexpected", msg=repr(value)):
                self.fetch(self.body(payload))


if __name__ == "__main__":
    unittest.main()
