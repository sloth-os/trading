"""The quant workbench services: strategy library, backtest and optimization jobs, bots.

The pure quant code lives in :mod:`app.quant`; this package persists its inputs and results, runs the
heavy work in worker processes and binds strategies to paper accounts. ``app.workbench.plugin`` plugs
the services into the application.
"""
