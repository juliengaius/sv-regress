# sv-regress

Runs a set of SystemVerilog testbenches with one command and prints a pass/fail table. It works with Vivado XSim and Icarus Verilog.

```
RESULT  TEST                        TIME  FIRST ERROR
PASS    market_pack_decoder_tb      4.6s
PASS    order_decoder_tb            4.3s
PASS    top_of_book_tb              4.4s
PASS    market_pipeline_tb          4.9s
PASS    market_data_pipeline_tb     5.1s

5 passed, 0 failed in 23.5s. Logs are in the logs folder.
```

*The five testbenches from [Aegis](https://github.com/juliengaius/aegis), my FPGA market-data pipeline, on XSim 2025.2.*

## Why I built it

My old test script only looked for failure messages. When a testbench quit before checking anything, there was no failure message, so the script reported 0 failures.

No error message doesn't prove that a test ran. This tool passes a test only when there is clear proof that it passed.

| What happens | Result |
|--------------|--------|
| Clear pass message, no errors | PASS |
| Any error or failure message | FAIL, showing the first one |
| Test ends without a pass message | FAIL |
| Test hangs | FAIL after the time limit |
| Code doesn't compile | FAIL, showing the compiler error |

A mistake in the test list, such as a misspelled option or a missing file, stops the whole run so that no test is skipped by accident.

## Usage

You need Python 3.11 or newer and a simulator on your PATH. For XSim on Windows, run Vivado's `settings64.bat` in Command Prompt first.

List your tests in a `regress.toml` file in your project:

```toml
sim = "xsim"        # or "icarus"
timeout = 60        # seconds allowed per test

[[test]]
top = "order_decoder_tb"
sources = ["rtl/order_decoder.sv", "tb/order_decoder_tb.sv"]
```

Then run this from the same folder:

```
python path/to/regress.py
```

To run one testbench without a list:

```
python path/to/regress.py --top order_decoder_tb rtl/order_decoder.sv tb/order_decoder_tb.sv
```

Each testbench needs to print `TEST PASSED`, or a line like `ALL DECODER TESTS PASSED`, when it finishes successfully. The exit code is 0 only if every test passes, so it can be used in CI.

## Testing the tool

The tool's own tests use fake logs and fake simulators, so they run without Vivado:

```
python -m pip install pytest
python -m pytest
```

## Status

- **Working:** XSim on Windows, Icarus Verilog on Linux.
- **Written but not yet run on a real testbench:** UVM mode and random seeds.
- **Planned:** running tests in parallel, and Synopsys VCS support.
