# ChainQABench

[Website](https://xhrisxavis23.github.io/chainqabench/) · [Paper](https://xhrisxavis23.github.io/chainqabench/ChainQABench.pdf) · [Benchmark](benchmark/) · [Evidence hierarchy](evidence-hierarchy/) · [Data release](https://github.com/xhrisxavis23/chainqabench/releases/tag/v1.0.0)

ChainQABench evaluates evidence-grounded question answering over Ethereum data. Its 160 expert-curated questions cover asset flows, exchange attribution, MEV-related interactions, and AMM wash-trading patterns.

| Resource | Contents |
|---|---|
| [Benchmark](benchmark/) | Questions, typed references, grading rules, scorer, prompts, and four task rulebooks |
| [Evidence hierarchy](evidence-hierarchy/) | L1–L4 builders and a worked example tracing a swap pair to its raw logs |
| [Precomputed units and provenance](https://github.com/xhrisxavis23/chainqabench/releases/tag/v1.0.0) | Six analytical unit tables and their membership links in Parquet |

Start with [questions.jsonl](benchmark/questions.jsonl) for model inputs. Keep reference answers separate during evaluation. The paper describes how the authors independently verified the references. The independent verifier, full Ethereum snapshot and external label tables are outside this release.

## Local preview

Run `python3 -m http.server 8000` from this directory and open [localhost](http://localhost:8000/). The site includes the 11-model comparison from Table 6 and four examples adapted from Appendix G.

The Inter and Space Grotesk fonts are distributed under the SIL Open Font License. See the license files in `assets/`.
