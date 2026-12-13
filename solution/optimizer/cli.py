#!/usr/bin/env python3
"""./optimize program.mini schema.json  ->  an equivalent (cheaper) MiniVM program on stdout.

Safety wrapper: everything runs under a 0.80 s wall-clock budget. On any parse error,
unknown construct, internal exception, failed sanity check or deadline, the ORIGINAL
program is printed verbatim. The process always exits 0 once it has read the program.

Debug:  --report   print per-instruction analysis and cost estimates instead of a program
        MINIVM_OPT_DEBUG=1   explain fallbacks on stderr
        MINIVM_OPT_BUDGET=s  override the 0.80 s budget (tests only)
"""
import time

T0 = time.monotonic()

import os  # noqa: E402
import sys  # noqa: E402
BUDGET = float(os.environ.get("MINIVM_OPT_BUDGET", "0.80"))  # override only for tests
MAX_ROUNDS = 4
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


class Deadline(Exception):
    pass


def check_deadline():
    if time.monotonic() - T0 > BUDGET:
        raise Deadline("internal budget of %.2fs exceeded" % BUDGET)


def _arm_alarm():
    """Hard backstop: SIGALRM interrupts even a pass stuck in a long loop (POSIX only)."""
    try:
        import signal

        def on_alarm(signum, frame):
            raise Deadline("alarm")
        signal.signal(signal.SIGALRM, on_alarm)
        signal.setitimer(signal.ITIMER_REAL, max(0.05, BUDGET - (time.monotonic() - T0)))
        return signal
    except (ImportError, AttributeError, ValueError):
        return None


def _disarm(signal):
    if signal is not None:
        signal.setitimer(signal.ITIMER_REAL, 0)


def load_passes():
    """Pass pipeline, in order. Each: fn(prog, schema, check) -> Program."""
    from passes import dce, filters, fold, latemat, plans
    # filters before latemat: pushing a filter before a SORT needs the un-composed
    # gather shape, which latemat rewrites away
    return [("dce", dce.run), ("fold", fold.run), ("filters", filters.run),
            ("latemat", latemat.run), ("plans", plans.run)]


def compile_program(text, schema):
    import analysis
    import cost
    import ir
    import syntax
    prog = analysis.analyze(ir.build(syntax.parse(text)), schema)
    cost.estimate(prog, schema)
    return prog


def optimize(text, schema):
    import ir
    orig = compile_program(text, schema)
    check_deadline()
    # Fixed-point loop: keep the cheapest plan seen, re-running the pipeline while it
    # still finds improvements and the budget allows.
    #
    # The best plan is snapshotted as TEXT the moment it is accepted. Passes rewrite the
    # IR in place, so holding on to a Program object would let a later pass mutate the
    # plan we intended to keep.
    passes = load_passes()
    best_text, best_cost = text, orig.est_cost
    prog = orig
    for _ in range(MAX_ROUNDS):
        before = prog.est_cost
        for name, fn in passes:
            prog = fn(prog, schema, check_deadline)
            check_deadline()
            # ties go to the newer plan: a simplification with equal estimated cost (e.g. a
            # comparison folded to FILL) is still progress and may enable later passes
            if prog.est_cost <= best_cost:
                best_text, best_cost = ir.emit(prog), prog.est_cost
        if prog.est_cost >= before - 1e-9:
            break
    out = best_text
    # ---- sanity checks on what we are about to print
    new = compile_program(out, schema)
    if len(new.out.args) != len(orig.out.args):
        raise AssertionError("OUT arity changed")
    if len(new.nodes) > 20000:
        raise AssertionError("instruction limit")
    if new.est_cost > orig.est_cost * 1.0001 + 1:
        raise AssertionError("estimated cost regressed: %.0f > %.0f" % (new.est_cost, orig.est_cost))
    return out


def main(argv):
    report = "--report" in argv
    args = [a for a in argv if a != "--report"]
    if len(args) != 2:
        sys.stderr.write("usage: optimize [--report] program.mini schema.json\n")
        return 2
    prog_path, schema_path = args
    with open(prog_path, encoding="utf-8") as f:
        text = f.read()
    sig = _arm_alarm()
    try:
        import schema as schema_mod
        sch = schema_mod.load(schema_path)
        if report:
            import analysis
            prog = compile_program(text, sch)
            _disarm(sig)
            sys.stdout.write(analysis.report(prog) + "\nestimated cycles: %.0f\n" % prog.est_cost)
            return 0
        out = optimize(text, sch)
        _disarm(sig)
    except BaseException as e:  # noqa: B902 - any failure means: print the original
        _disarm(sig)
        if isinstance(e, (KeyboardInterrupt, SystemExit)) and not isinstance(e, Deadline):
            raise
        if os.environ.get("MINIVM_OPT_DEBUG"):
            sys.stderr.write("optimize: fallback to original (%s: %s)\n" % (type(e).__name__, e))
        out = text
    sys.stdout.write(out)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
