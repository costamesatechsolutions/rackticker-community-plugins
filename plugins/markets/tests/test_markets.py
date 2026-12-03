import json
import unittest

import plugin as markets


def market(event, title, question, yes, volume, group=""):
    return {"question": question, "groupItemTitle": group, "outcomes": '["Yes", "No"]',
            "outcomePrices": json.dumps([str(yes), str(1 - yes)]), "volume24hr": volume,
            "oneDayPriceChange": 0.01, "closed": False,
            "events": [{"id": event, "title": title, "volume24hr": None}]}


class PolymarketTests(unittest.TestCase):
    def test_flat_markets_are_grouped_back_into_their_events(self):
        raw = json.dumps([
            market("1", "Fed decision in December?", "Cut?", .7, 900, "Cut"),
            market("1", "Fed decision in December?", "Hold?", .25, 400, "Hold"),
            market("2", "Will it snow in LA?", "Snow?", .02, 50),
        ]).encode()
        rows = markets.polymarket_rows(raw)
        self.assertTrue(rows[0]["title"].upper().startswith("FED DECISION IN DECEMBER"))
        fed = rows[0]
        self.assertFalse(fed["binary"])
        self.assertEqual([o["label"].upper() for o in fed["outcomes"]], ["CUT", "HOLD"])
        self.assertEqual(fed["volume"], 1300)
        snow = rows[1]
        self.assertTrue(snow["binary"])
        self.assertEqual(snow["outcomes"][0]["label"], "YES")

    def test_odd_entries_are_skipped_not_fatal(self):
        raw = json.dumps([None, {"events": "nope"}, market("3", "Real", "Real?", .5, 10)]).encode()
        self.assertEqual(len(markets.polymarket_rows(raw)), 1)

    def test_the_feed_asks_for_markets_not_events_with_every_market(self):
        self.assertIn("/markets?", markets.POLYMARKET)
        self.assertLessEqual(markets.MAX_FEED_BYTES, 8_000_000)


if __name__ == "__main__":
    unittest.main()
