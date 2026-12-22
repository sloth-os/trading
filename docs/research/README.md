# Research

Reports written in December 2026: some before the platform was designed, some afterwards to check it. The table says how far each one
got. The design documents in [`docs/design/`](../design/00-overview.md) describe what was built; where
a report and a design document differ, the design document is right.

| Report | State | Content |
|---|---|---|
| [01 Market data sources](01-market-data.md) | complete | Public price, quote, news and calendar sources, probed from the development machine on 2026-12-10: endpoints, formats, limits, terms, adjustment rules, a design for the synthetic market. Recorded responses are in [`samples/`](samples/) |
| [02 Prior art](02-prior-art.md) | complete | Comparable products, education simulators, model-driven trading and applications with own model endpoints, read on 2026-12-22: comparison table, ten gaps with a recommendation each, lessons for agents. Nothing was installed or tried out |
| [03 Simulator and quant engine](03-simulator-backtest-engineering.md) | complete | Order types and fill models (a proposal from before the build). Accounting, margin, performance measures, indicators and overfitting: the rules and formulas of the platform compared with regulators, papers and documentation on 2026-12-22, with two defects found and fixed, and test vectors that run with the backend tests |
| [04 LLM API compatibility](04-llm-api-compatibility.md) | complete | Both protocols, checked against the installed SDKs; vendor differences from documentation. No request was sent to a vendor's model API |
| [05 Security](05-security.md) | complete | 90 requirements from OWASP, NIST and vendors compared with the code on 2026-12-22: ten weaknesses found and repaired, the open ones in order of value (first of all: common passwords are accepted). No attack was run |
| [06 Technology stack](06-web-stack-architecture.md) | partial | Version matrices for backend and web client, the backend part, and its validation log. Frontend, deployment and reference architecture were never researched; sections 3 to 5, 7 and 8 do not exist |

## What the design relied on where research is missing

- **Prior art**: the platform was designed before comparable products were studied. Only the fill rules had been surveyed (report 03 §1.1).
  Report 02 made the comparison afterwards; statements about other products in the design documents are general knowledge unless they cite a report.
- **Simulator and quant engine**: the rules in [`03-simulator.md`](../design/03-simulator.md) and [`04-quant.md`](../design/04-quant.md)
  were decided first and checked against sources afterwards. Report 03 lists for each rule what the source says, what the code does and
  whether a difference is deliberate; its section 7 names what could not be checked. Tests add independent reference implementations
  of the indicators, invariant and golden tests of the backtester, tests of the accounting, and a check that the past
  does not change when future bars do.
- **Security**: [`09-security.md`](../design/09-security.md) was written from general practice and compared with public guidance
  afterwards, in report 05. Sections 9 and 10 of report 04 cover the model endpoints and prompt injection in more detail.
- **Frontend and deployment**: only the versions were researched (report 06 §1.3); the rest was decided while building; see [`08-frontend.md`](../design/08-frontend.md) and
  [`10-operations.md`](../design/10-operations.md).

## Reading the reports

- They are records of a date. Endpoints, limits, prices and versions change.
- Report 01 marks what was verified live **[V]**, documented **[D]** or inferred **[I]**. Later findings are in
  [`02-market-data.md`](../design/02-market-data.md): Nasdaq did not answer from the development machine in the second half
  of December 2026, which is why Tencent was added as a fallback.
- Several sources that report 01 recommends (Sina, Kraken, FRED, SEC EDGAR, Nasdaq Trader) are not in this version.
