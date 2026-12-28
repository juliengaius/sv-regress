"""regress: run SystemVerilog testbenches and decide if they passed.

Run every test listed in regress.toml:

    python regress.py

Run one testbench without a list:

    python regress.py --top order_decoder_tb rtl/order_decoder.sv tb/order_decoder_tb.sv
"""
import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Job:
    """Everything needed to run one test."""
    top: str                    # name of the testbench module
    sources: list               # full paths to the .sv files
    build_dir: Path             # where the simulator puts its files
    uvm: bool = False
    uvm_test: str | None = None  # which UVM test class to run
    seed: int | None = None

    @property
    def name(self):
        """Name used for the log file, such as order_decoder_tb or my_test_5."""
        base = self.uvm_test or self.top
        return base if self.seed is None else f"{base}_{self.seed}"


# simulators

class XSim:
    """Commands for AMD's Vivado simulator."""

    def check(self, job):
        """XSim supports every option we have, so there is nothing to reject."""

    def compile(self, job):
        uvm = ["-L", "uvm"] if job.uvm else []
        return ["xvlog", "-sv", *uvm, *job.sources]

    def elaborate(self, job):
        uvm = ["-L", "uvm"] if job.uvm else []
        return ["xelab", *uvm, "-timescale", "1ns/1ps", job.top, "-s", "snapshot"]

    def run(self, job):
        command = ["xsim", "snapshot", "-runall"]
        if job.seed is not None:
            command += ["-sv_seed", str(job.seed)]
        if job.uvm_test:
            # Windows .bat files can split arguments at "=", so this option
            # goes in a file instead of on the command line.
            options = job.build_dir / "xsim_options.txt"
            options.write_text(f"-testplusarg UVM_TESTNAME={job.uvm_test}\n")
            command += ["-f", options.name]
        return command


class Icarus:
    """Commands for Icarus Verilog, the free simulator."""

    def check(self, job):
        if job.uvm or job.seed is not None:
            raise ValueError("Icarus can't run UVM or set a seed here. Use --sim xsim.")

    def compile(self, job):
        return ["iverilog", "-g2012", "-s", job.top, "-o", "sim.vvp", *job.sources]

    def elaborate(self, job):
        return None             # iverilog already did this while compiling

    def run(self, job):
        return ["vvp", "-n", "sim.vvp"]


SIMULATORS = {"xsim": XSim, "icarus": Icarus}


# pass/fail

# "TEST PASSED", or a summary such as "ALL DECODER TESTS PASSED".
PASS_LINE = re.compile(r"\bTEST PASSED\b|\bALL\b.*\bTESTS PASSED\b")

# "FAIL" anywhere, or a line that starts with Error:/Fatal: in any case.
FAIL_LINE = re.compile(r"\bFAIL(ED)?\b|^\s*(?i:error|fatal)\s*:")

UVM_PROBLEM = re.compile(r"^\s*UVM_(ERROR|FATAL)\s+(?![\s:])|^\s*(?i:error|fatal)\s*:")


def judge(log, uvm=False):
    """Read a simulation log and return (passed, reason).

    A test must prove that it passed. If there is no clear result, it fails.
    """
    pattern = UVM_PROBLEM if uvm else FAIL_LINE
    for line in log.splitlines():
        if pattern.search(line):
            return False, line.strip()

    if not uvm:
        if PASS_LINE.search(log):
            return True, ""
        return False, "no pass message in the log"

    # UVM prints a summary at the end with a count for each severity.
    _, found, summary = log.rpartition("UVM Report Summary")
    if not found:
        return False, "no UVM report summary in the log"
    for severity in ("UVM_ERROR", "UVM_FATAL"):
        count = re.search(rf"{severity}\s*:\s*(\d+)", summary)
        if count is None:
            return False, f"no {severity} count in the UVM summary"
        if int(count.group(1)) > 0:
            return False, f"{severity} count is {count.group(1)}"
    return True, ""


# running

def stop(process):
    """Stop a program and anything it started."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                       capture_output=True)
    else:
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def find_program(name):
    """Find a program's full path, or None if it isn't on the PATH.

    Vivado has both "xvlog" (Linux) and "xvlog.bat" (Windows) in one folder,
    so on Windows we ask for the .bat first.
    """
    if os.name == "nt":
        return shutil.which(name + ".bat") or shutil.which(name)
    return shutil.which(name)


def run_command(command, folder, log_file, timeout):
    """Run one command, add its output to the log, and return its exit code.

    Returns None if it ran out of time.
    """
    program = find_program(command[0])
    if program is None:
        raise FileNotFoundError(command[0])
    log_file.write(f"\n$ {' '.join(map(str, command))}\n".encode())
    log_file.flush()
    process = subprocess.Popen([program, *map(str, command[1:])], cwd=folder,
                               stdin=subprocess.DEVNULL, stdout=log_file,
                               stderr=subprocess.STDOUT,
                               start_new_session=os.name != "nt")
    try:
        return process.wait(timeout=max(timeout, 0))
    except subprocess.TimeoutExpired:
        stop(process)
        return None
    except KeyboardInterrupt:
        stop(process)
        raise


def run_test(simulator, job, log_path, timeout):
    """Compile, elaborate and run one test. Returns (passed, reason)."""
    simulator.check(job)
    shutil.rmtree(job.build_dir, ignore_errors=True)   # never reuse an old build
    job.build_dir.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout

    with open(log_path, "wb") as log_file:
        for stage in ("compile", "elaborate", "run"):
            command = getattr(simulator, stage)(job)
            if command is None:
                continue
            start = log_file.tell()
            code = run_command(command, job.build_dir, log_file,
                               deadline - time.monotonic())
            if code is None:
                return False, f"timed out after {timeout:g} s during {stage}"
            log_file.flush()
            # Skip the "$ command" line so file names can't affect the result.
            output = log_path.read_bytes()[start:].decode(errors="replace")
            output = output.lstrip("\n").partition("\n")[2]
            if stage == "run":
                passed, reason = judge(output, job.uvm)
                if passed and code != 0:
                    return False, f"simulator exited with code {code}"
                return passed, reason
            if code != 0:
                lines = [line.strip() for line in output.splitlines()
                         if "error" in line.lower()]
                return False, f"{stage}: {lines[0] if lines else f'exit code {code}'}"


# test list

FILE_OPTIONS = {"sim", "timeout", "test"}
TEST_OPTIONS = {"top", "sources", "uvm", "uvm_test", "seed"}


def make_job(top, sources, uvm=False, uvm_test=None, seed=None):
    """Check one test's settings and turn them into a Job."""
    if uvm_test and not uvm:
        raise ValueError(f"{top}: a UVM test name needs UVM turned on")
    for name in (top, uvm_test):
        if name and not re.fullmatch(r"[A-Za-z_]\w*", name):
            raise ValueError(f"not a valid module or test name: {name}")
    if not sources:
        raise ValueError(f"{top}: no source files given")
    for source in sources:
        if not source.is_file():
            raise ValueError(f"{top}: file not found: {source}")
    job = Job(top, [s.resolve() for s in sources], Path(), uvm, uvm_test, seed)
    job.build_dir = (Path("build") / job.name).resolve()
    return job


def load_tests(path):
    """Read the test list. Returns (jobs, settings).

    Any mistake in the file stops everything, so a typo can't skip a test.
    """
    with open(path, "rb") as file:
        settings = tomllib.load(file)
    tests = settings.get("test", [])
    if not tests:
        raise ValueError(f"no tests listed in {path}")
    unknown = settings.keys() - FILE_OPTIONS
    for test in tests:
        unknown |= test.keys() - TEST_OPTIONS
        if "top" not in test:
            raise ValueError("every [[test]] needs a top")
    if unknown:
        raise ValueError(f"unknown option in {path}: {', '.join(sorted(unknown))}")

    jobs = []
    for test in tests:
        # File paths are relative to the folder that holds the list.
        sources = [path.parent / s for s in test.get("sources", [])]
        jobs.append(make_job(**{**test, "sources": sources}))
    names = [job.name for job in jobs]
    for name in names:
        if names.count(name) > 1:
            raise ValueError(f"{name} is listed twice")
    return jobs, settings


def run_all(simulator, jobs, timeout):
    """Run every job, printing a table row as each finishes. Returns the fail count."""
    for job in jobs:
        simulator.check(job)            # find setup mistakes before running anything
    width = max(len("TEST"), *(len(job.name) for job in jobs))
    print(f"{'RESULT':<8}{'TEST':<{width + 2}}{'TIME':>7}  FIRST ERROR")
    failed = 0
    started = time.monotonic()
    for job in jobs:
        begin = time.monotonic()
        passed, reason = run_test(simulator, job, Path("logs") / f"{job.name}.log", timeout)
        seconds = time.monotonic() - begin
        failed += not passed
        print(f"{'PASS' if passed else 'FAIL':<8}{job.name:<{width + 2}}"
              f"{seconds:>6.1f}s  {reason}".rstrip(), flush=True)
    print(f"\n{len(jobs) - failed} passed, {failed} failed "
          f"in {time.monotonic() - started:.1f}s. Logs are in the logs folder.")
    return failed


# command line

def main(argv=None):
    parser = argparse.ArgumentParser(description="Run SystemVerilog testbenches.")
    parser.add_argument("sources", nargs="*", type=Path, help=".sv files (with --top)")
    parser.add_argument("--config", type=Path, default=Path("regress.toml"),
                        help="test list to run (default: regress.toml)")
    parser.add_argument("--top", help="run just this testbench module, without a list")
    parser.add_argument("--sim", choices=SIMULATORS)
    parser.add_argument("--uvm", action="store_true", help="this is a UVM testbench")
    parser.add_argument("--test", help="UVM test name (needs --uvm)")
    parser.add_argument("--seed", type=int, help="random seed")
    parser.add_argument("--timeout", type=float, help="seconds allowed per test")
    args = parser.parse_args(argv)

    if not args.top and (args.sources or args.uvm or args.test or args.seed is not None):
        parser.error("source files, --uvm, --test and --seed need --top")

    try:
        if args.top:
            jobs = [make_job(args.top, args.sources, args.uvm, args.test, args.seed)]
            settings = {}
        else:
            if not args.config.is_file():
                parser.error(f"can't find {args.config}. Run this from the folder that has it.")
            jobs, settings = load_tests(args.config)

        # The command line wins over the file, which wins over the defaults.
        sim = args.sim or settings.get("sim", "xsim")
        if sim not in SIMULATORS:
            raise ValueError(f"unknown simulator: {sim}")
        timeout = args.timeout or settings.get("timeout", 60)
        failed = run_all(SIMULATORS[sim](), jobs, timeout)
    except FileNotFoundError as error:
        parser.error(f"can't find '{error.args[0]}'. Is the simulator on your PATH?")
    except ValueError as error:
        parser.error(str(error))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
