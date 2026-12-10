"""Pure simulation engine: order matching, accounting, margin and corporate actions.

No I/O, no database, no clock. Shared by the backtester (``app.quant``) and the simulator services
(``app.sim``) so that a strategy is executed by exactly the same rules everywhere.
"""
