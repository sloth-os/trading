"""Market data: one interface to prices, corporate actions, reference data and trading calendars.

Consumers depend on :class:`app.marketdata.api.MarketData` and the value types in
:mod:`app.marketdata.types`. The application builds the implementation with
:func:`app.marketdata.registry.build_market_data`; submodules are imported from their own paths
(importing this package stays cheap and free of side effects).
"""
