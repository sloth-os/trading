# Research

Reports written in December 2026, before and while the platform was designed. Two were completed; the others were interrupted and are
kept as far as they got. The design documents in [`docs/design/`](../design/00-overview.md) describe what was built; where
a report and a design document differ, the design document is right.

| Report | State | Content |
|---|---|---|
| [01 Market data sources](01-market-data.md) | complete | Public price, quote, news and calendar sources, probed from the development machine on 2026-12-10: endpoints, formats, limits, terms, adjustment rules, a design for the synthetic market. Recorded responses are in [`samples/`](samples/) |
| 02 Prior art | not written | Comparison with existing platforms |
| [03 Simulator and quant engine](03-simulator-backtest-engineering.md) | partial | Only section 1, order lifecycle, order types and fill models. Accounting, margin, metrics, strategy language and overfitting were planned and not written. A table of test vectors was announced and is missing |
| [04 LLM API compatibility](04-llm-api-compatibility.md) | complete | Both protocols, checked against the installed SDKs; vendor differences from documentation. No request was sent to a vendor's model API |
| 05 Security | not written | Threat model and hardening |
| [06 Technology stack](06-web-stack-architecture.md) | partial | Version matrices, and the backend part with a validation log. The frontend, deployment, reference architecture and source list are placeholders |

## What the design relied on where research is missing

- **Prior art**: report 03 §1.1 surveys how other simulators fill orders. Nothing else was reviewed; further statements about other
  products in the design are general knowledge, not findings.
- **Simulator and quant engine**: the rules in [`03-simulator.md`](../design/03-simulator.md) and [`04-quant.md`](../design/04-quant.md)
  are design decisions based on common brokerage and charting conventions and on published formulas. They are backed by tests:
  independent reference implementations of the indicators, invariant and golden tests of the backtester and tests of the accounting, and a check that the past
  does not change when future bars do.
- **Security**: [`09-security.md`](../design/09-security.md) is a threat model written from general practice. Sections 9 and 10 of report
  04 cover the model endpoints and prompt injection.
- **Frontend and deployment**: decided while building; see [`08-frontend.md`](../design/08-frontend.md) and
  [`10-operations.md`](../design/10-operations.md).

## Reading the reports

- They are records of a date. Endpoints, limits, prices and versions change.
- Report 01 marks what was verified live **[V]**, documented **[D]** or inferred **[I]**. Later findings are in
  [`02-market-data.md`](../design/02-market-data.md): Nasdaq did not answer from the development machine in the second half
  of December 2026, which is why Tencent was added as a fallback.
- Several sources that report 01 recommends (Sina, Kraken, FRED, SEC EDGAR, Nasdaq Trader) are not in this version.
