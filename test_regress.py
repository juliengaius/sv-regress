"""Tests for regress. None of these need a simulator installed."""
import sys

import pytest

from regress import Icarus, Job, XSim, judge, load_tests, main, run_all, run_test

UVM_SUMMARY = """UVM_INFO @ 0: reporter [RNTST] Running test my_test...
--- UVM Report Summary ---
** Report counts by severity
UVM_INFO :    5
UVM_WARNING :    0
UVM_ERROR :    {errors}
UVM_FATAL :    {fatals}
"""


@pytest.mark.parametrize("log", [
    "TEST PASSED",
    "PASS: reset\nALL DECODER TESTS PASSED\n$finish called",
])
def test_clear_pass(log):
    assert judge(log) == (True, "")


@pytest.mark.parametrize("log", [
    "",                                     # printed nothing
    "PASS: reset\nPASS: buy order",         # stopped before the final message
    "TEST FAILED: wrong price",
    "Fatal: BUY ORDER FAIL: price",         # XSim style
    "FATAL: tb.sv:65: wrong price",         # Icarus style
    "Error: assertion violated\nALL TESTS PASSED",  # error, then a pass message
])
def test_everything_else_fails(log):
    assert judge(log)[0] is False


def test_reports_the_first_problem():
    assert judge("PASS: reset\nFatal: first\nFatal: second")[1] == "Fatal: first"


def test_uvm_summary_spacing_does_not_matter():
    log = UVM_SUMMARY.format(errors=0, fatals=0).replace(" :", "   :")
    assert judge(log, uvm=True) == (True, "")


def test_uvm_pass():
    assert judge(UVM_SUMMARY.format(errors=0, fatals=0), uvm=True) == (True, "")


@pytest.mark.parametrize("log", [
    UVM_SUMMARY.format(errors=2, fatals=0),
    UVM_SUMMARY.format(errors=0, fatals=1),
    "UVM_INFO @ 0: reporter [RNTST] Running test my_test...",   # crashed early
    "Error: assertion violated\n" + UVM_SUMMARY.format(errors=0, fatals=0),
    "TEST PASSED",                          # not a UVM summary
])
def test_uvm_fail(log):
    assert judge(log, uvm=True)[0] is False


def test_xsim_uvm_commands(tmp_path):
    job = Job("tb", ["tb.sv"], tmp_path, uvm=True, uvm_test="my_test", seed=5)
    assert XSim().compile(job) == ["xvlog", "-sv", "-L", "uvm", "tb.sv"]
    assert XSim().elaborate(job)[:3] == ["xelab", "-L", "uvm"]
    assert "-sv_seed" in XSim().run(job)
    assert "UVM_TESTNAME=my_test" in (tmp_path / "xsim_options.txt").read_text()
    assert job.name == "my_test_5"


def test_icarus_rejects_uvm(tmp_path):
    with pytest.raises(ValueError):
        Icarus().check(Job("tb", [], tmp_path, uvm=True))


class FakeSim:
    """Pretends to be a simulator by running small Python programs."""

    def __init__(self, compile="pass", run="print('TEST PASSED')"):
        self.compile_code, self.run_code = compile, run

    def check(self, job): pass
    def compile(self, job): return [sys.executable, "-c", self.compile_code]
    def elaborate(self, job): return None
    def run(self, job): return [sys.executable, "-c", self.run_code]


@pytest.mark.parametrize("sim, timeout, passed, reason", [
    (FakeSim(), 20, True, ""),
    (FakeSim(compile="print('ERROR: bad syntax'); exit(1)"), 20, False, "bad syntax"),
    (FakeSim(run="print('TEST PASSED'); exit(3)"), 20, False, "code 3"),
    (FakeSim(run="import time; time.sleep(60)"), 1, False, "timed out"),
])
def test_whole_run(tmp_path, sim, timeout, passed, reason):
    job = Job("tb", [], tmp_path / "build")
    result = run_test(sim, job, tmp_path / "logs" / "tb.log", timeout)
    assert result[0] is passed
    assert reason in result[1]


def write_list(folder, text):
    (folder / "a.sv").write_text("")
    path = folder / "regress.toml"
    path.write_text(text)
    return path


def test_loads_a_list(tmp_path):
    path = write_list(tmp_path, """
        sim = "icarus"
        [[test]]
        top = "a_tb"
        sources = ["a.sv"]
        [[test]]
        top = "b_tb"
        sources = ["a.sv"]
    """)
    jobs, settings = load_tests(path)
    assert [job.name for job in jobs] == ["a_tb", "b_tb"]
    assert settings["sim"] == "icarus"


@pytest.mark.parametrize("text, message", [
    ("", "no tests"),
    ("[[test]]\nsources = ['a.sv']", "needs a top"),
    ("[[test]]\ntop = 'a'\nsources = ['missing.sv']", "file not found"),
    ("[[test]]\ntop = 'a'\nsorces = ['a.sv']", "unknown option"),
    ("[[test]]\ntop = 'a'\nsources = ['a.sv']\n" * 2, "listed twice"),
    ("[[test]", "Expected"),                # broken TOML
])
def test_a_bad_list_stops_everything(tmp_path, text, message):
    with pytest.raises(ValueError, match=message):
        load_tests(write_list(tmp_path, text))


def test_keeps_going_after_a_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    class Sim(FakeSim):
        def run(self, job):
            text = "TEST FAILED: oops" if job.top == "bad" else "TEST PASSED"
            return [sys.executable, "-c", f"print({text!r})"]

    jobs = [Job(name, [], tmp_path / "build" / name) for name in ("ok1", "bad", "ok2")]
    assert run_all(Sim(), jobs, 20) == 1
    output = capsys.readouterr().out
    assert "2 passed, 1 failed" in output
    assert "oops" in output


def test_missing_list_is_an_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stop:
        main([])
    assert stop.value.code != 0
