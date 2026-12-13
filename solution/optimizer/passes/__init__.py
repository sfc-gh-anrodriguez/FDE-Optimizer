"""Rewrite passes. Each pass is a function pass(prog, schema, check) -> Program.

A pass returns a NEW Program (built by `util.rebuild`, i.e. emit + re-parse + re-analyze),
so analysis facts and cost estimates are always consistent with the code that will be printed.
`check` is a callable that raises Deadline when the optimizer's budget is spent.
"""
