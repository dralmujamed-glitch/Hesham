"""Offline tests for kw.py on synthetic KFH.KW charts (no network).

    python3 .claude/skills/boursa-kuwait/tests/test_kw.py
"""
import contextlib, io, json, os, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import kw  # noqa: E402


def run(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = kw.main(list(argv))
    return code, buf.getvalue()


class KWTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.data = os.path.join(cls.tmp, "data")
        os.makedirs(cls.data)
        subprocess.check_call([sys.executable, os.path.join(HERE, "make_fixture.py"), cls.data], stdout=subprocess.DEVNULL)
        cls.cwd = os.getcwd()
        os.chdir(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        os.chdir(cls.cwd)

    def test_1_status(self):
        self.assertIn("open", run("status", "--now", "2026-11-05 10:30")[1])          # Thursday
        self.assertIn("weekend", run("status", "--now", "2026-11-06 10:30")[1])       # Friday
        self.assertIn("closing-auction", run("status", "--now", "2026-11-05 12:35")[1])

    def test_2_ticks(self):
        cfg = kw.DEFAULTS
        self.assertEqual(kw.tick_for(99.9, cfg), 0.1)
        self.assertEqual(kw.tick_for(760, cfg), 1.0)
        self.assertEqual(kw.round_tick(983.7, cfg, "down"), 983.0)
        self.assertEqual(kw.round_tick(57.36, cfg, "down"), 57.3)

    def test_3_chain(self):
        code, out = run("scan", "--symbols", "KFH", "--offline", self.data, "--now", "2026-11-05 13:00")
        self.assertIn("breakout_20d", out)
        code, out = run("entry", "KFH.KW", "--offline", self.data, "--date", "2026-11-05", "--now", "2026-11-05 12:50")
        self.assertIn("TRIGGERED at 09:20", out)
        self.assertEqual(run("plan", "--stop", "mid", "--target-r", "2")[0], 0)
        plan = json.load(open("trader/kw/plan.json"))
        self.assertLess(plan["stop_fils"], plan["entry_fils"])
        self.assertEqual(plan["target_r"], 2.0)
        code, out = run("timemachine", "--offline", self.data, "--replays", "2000")
        self.assertEqual(code, 0, out)
        tm = json.load(open("trader/kw/timemachine.json"))
        self.assertEqual(sum(tm["outcomes"].values()), 2000)
        self.assertEqual(tm["bars_per_session"], 44)
        code, out = run("size", "--capital", "100000", "--max-loss", "50")
        order = json.load(open("trader/kw/orders.json"))[0]
        self.assertLessEqual(order["max_loss_at_stop_kwd"], 50.0 + 1e-9)
        self.assertFalse(order["placed"])

    def test_4_refusals(self):
        self.assertIn("at or above the entry", run("plan", "--entry", "760", "--stop", "price", "--stop-price", "765",
                                                   "--symbol", "X.KW", "--no-write")[1])
        self.assertIn("not a Boursa Kuwait trading day", run("entry", "KFH.KW", "--offline", self.data,
                                                             "--date", "2026-11-06", "--now", "2026-11-06 12:00")[1])

    def test_5_shariah(self):
        code, out = run("shariah", "--mcap", "100", "--debt", "35")
        self.assertEqual(code, 1)
        self.assertIn("FAIL", out)
        code, out = run("shariah", "--activity", "yes", "--mcap", "100", "--debt", "10",
                        "--nonpermissible-income", "1", "--revenue", "100")
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
