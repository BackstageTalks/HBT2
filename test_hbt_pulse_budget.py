"""Synthetic same-HBT-key budget tests; durable failed attempts count."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import hbt_pulse
import hbt_pulse_budget as b

NOW=datetime(2099, 8, 15, 12, 0, tzinfo=timezone.utc)
DAY=NOW.astimezone(b.LOCAL).date().isoformat()


def receipt(state, book="tipsport", page=1, **change):
    p=Path(state)/b.ROOT/"receipts"/DAY/f"{book}-{page}.json"
    p.parent.mkdir(parents=True,exist_ok=True)
    data={"day":DAY,"bookmaker":book,"page":page,"scope":"handball","workflow_run_id":"123","workflow_attempt":"1","reserved_utc":NOW.isoformat()}
    data.update(change);p.write_text(json.dumps(data));return p


class BudgetTests(unittest.TestCase):
    def test_absence_and_failed_attempts(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(b.research_reserved(d,DAY),0)
            receipt(d)
            self.assertEqual(b.research_reserved(d,DAY),1)  # no response or page exists; still consumed
            receipt(d,"winamax",1)
            self.assertEqual(b.research_reserved(d,DAY),2)
            self.assertEqual(b.research_reserved(d,"2099-08-16"),0)

    def test_all_nine_and_same_key_limit(self):
        with tempfile.TemporaryDirectory() as d:
            for book in b.RESEARCH_BOOKS:
                for page in range(1,4):receipt(d,book,page)
            self.assertEqual(b.research_reserved(d,DAY),9)
            self.assertTrue(b.room(112,9,39))
            self.assertFalse(b.room(113,9,39))
            self.assertFalse(b.room(160,1,0))

    def test_retest_receipt_counts_and_never_resets_ordinary_usage(self):
        with tempfile.TemporaryDirectory() as d:
            base=receipt(d);original=base.read_bytes()
            data=json.loads(original);data["workflow_run_id"]="124"
            retry=base.with_name("tipsport-1-retest.json");retry.write_text(json.dumps(data))
            self.assertEqual(b.research_reserved(d,DAY),2)
            self.assertEqual(base.read_bytes(),original)
            self.assertTrue(b.room(119,2,39));self.assertFalse(b.room(120,2,39))
            out,saved,count=self.run_ordinary(d,144)
            self.assertEqual((out[1]["calls"],saved,count),(144,[],0))
            out,saved,count=self.run_ordinary(d,143)
            self.assertEqual(count,3)
            self.assertEqual([x["calls"] for x in saved],[158,146])
            self.assertEqual(b.research_reserved(d,DAY),2)
            self.assertEqual(saved[0]["calls"]+2,160)

    def test_malformed_retest_or_without_original_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            base=receipt(d)
            retry=base.with_name("tipsport-1-retest.json")
            data=json.loads(base.read_text())
            retry.write_text(json.dumps(data))
            with self.assertRaises(ValueError):b.research_reserved(d,DAY)  # same run is not new dispatch
            data["workflow_run_id"]="124";retry.write_text(json.dumps(data))
            self.assertEqual(b.research_reserved(d,DAY),2)
            receipt(d,"winamax",1)
            with self.assertRaises(ValueError):b.research_reserved(d,DAY)  # additional session incompatible
        with tempfile.TemporaryDirectory() as d:
            base=receipt(d);base.rename(base.with_name("tipsport-1-retest.json"))
            with self.assertRaises(ValueError):b.research_reserved(d,DAY)
        with tempfile.TemporaryDirectory() as d:
            base=receipt(d,page=2);data=json.loads(base.read_text());data["workflow_run_id"]="124"
            base.with_name("tipsport-2-retest.json").write_text(json.dumps(data))
            with self.assertRaises(ValueError):b.research_reserved(d,DAY)

    def test_unknown_count_and_corrupt_receipt_fail_closed(self):
        for x in (-1,10,True,None):self.assertFalse(b.room(0,x,39))
        for wrong in ({"day":"2099-08-16"},{"scope":"tennis"},{"bookmaker":"winamax"},{"page":True},{"reserved_utc":"2099-08-14T12:00Z"},{"workflow_run_id":"../bad"}):
            with tempfile.TemporaryDirectory() as d:
                receipt(d,**wrong)
                with self.assertRaises(ValueError):b.research_reserved(d,DAY)
        with tempfile.TemporaryDirectory() as d:
            p=receipt(d);p.write_text('{"scope":"handball","scope":"tennis"}')
            with self.assertRaises(ValueError):b.research_reserved(d,DAY)

    def test_extra_file_symlink_and_non_directory_fail(self):
        with tempfile.TemporaryDirectory() as d:
            p=receipt(d);(p.parent/"stray.txt").write_text("no")
            with self.assertRaises(ValueError):b.research_reserved(d,DAY)
        with tempfile.TemporaryDirectory() as d:
            p=receipt(d);p.rename(p.with_suffix(".orig"));p.symlink_to(p.with_suffix(".orig"))
            with self.assertRaises(ValueError):b.research_reserved(d,DAY)
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/"research").write_text("not directory")
            with self.assertRaises(ValueError):b.research_reserved(d,DAY)

    def run_ordinary(self,state,ordinary):
        reservations=[];usage={"day":DAY,"calls":ordinary}
        with patch.dict("os.environ",{hbt_pulse.KEY:"synthetic-only"}),patch.object(hbt_pulse,"wanted",return_value=True),\
                patch.object(hbt_pulse,"board",return_value=([],1,None)) as board,patch.object(hbt_pulse,"parse",return_value=([],[])):
            out=hbt_pulse.collect([],{},usage,lambda u:reservations.append(dict(u)),NOW,None,lambda _:None,
                                  lambda day:b.research_reserved(state,day))
        return out,reservations,board.call_count

    def test_ordinary_stops_if_research_receipt_consumes_headroom(self):
        with tempfile.TemporaryDirectory() as d:
            # Without the research receipt this would reserve 15 more and fit.
            receipt(d)
            out,saved,count=self.run_ordinary(d,145)
            self.assertEqual((out[1]["calls"],saved,count),(145,[],0))
            self.assertIn("daily limit",str(out[2]))

    def test_ordinary_exact_cap_and_original_usage_ledger_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            receipt(d)
            out,saved,count=self.run_ordinary(d,144)
            self.assertEqual(count,3)
            self.assertEqual([x["calls"] for x in saved],[159,147])
            self.assertEqual(out[1]["calls"],147)
            self.assertEqual(b.research_reserved(d,DAY),1)
            self.assertEqual(saved[0]["calls"]+1,160)

    def test_ordinary_corrupt_receipts_stop_without_reservation(self):
        with tempfile.TemporaryDirectory() as d:
            receipt(d).write_text('invalid')
            out,saved,count=self.run_ordinary(d,0)
            self.assertEqual((out[1]["calls"],saved,count),(0,[],0))
            self.assertIn("invalid research receipts",str(out[2]))

if __name__ == "__main__":unittest.main()
