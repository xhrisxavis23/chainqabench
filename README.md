# ChainQABench

[Project website](https://xhrisxavis23.github.io/chainqabench/) · [Paper](https://xhrisxavis23.github.io/chainqabench/ChainQABench.pdf) · [Results CSV](results.csv)

ChainQABench evaluates evidence-grounded question answering over Ethereum data. Its 160 expert-curated questions cover asset flows, exchange attribution, MEV-related interactions, and AMM wash-trading patterns.

This repository hosts the project website, paper, and scores for 11 language models. The task explorer summarizes four examples from Appendix G. The CSV contains the question and field accuracy percentages from Table 6 for each of four evidence conditions. The complete benchmark and verifier are separate from this site.

## Local preview

Run `python3 -m http.server 8000` in this directory and open [localhost](http://localhost:8000/). GitHub Pages serves the root of the main branch.

The Inter and Space Grotesk fonts are distributed under the SIL Open Font License. See the license files in `assets/`.
