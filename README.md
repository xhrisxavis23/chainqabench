# ChainQABench

**ICLR 2027** · A Benchmark for Evidence-Grounded Question Answering over Blockchain Data

Seungbin Kim\*, Seunghyeon Jung\*, Byungsoo Kang, Seongchan Park, Gaeun Kim, Hyunho Jeon, Daehyun Kim, Woojin Lee, Huisu Jang†

\* These authors contributed equally to this work.

† [Huisu Jang](mailto:yej523@ssu.ac.kr) is the corresponding author.

[Website](https://xhrisxavis23.github.io/chainqabench/) · [Paper](https://xhrisxavis23.github.io/chainqabench/ChainQABench.pdf) · [Benchmark](benchmark/) · [Evidence hierarchy](evidence-hierarchy/) · [Data release](https://github.com/xhrisxavis23/chainqabench/releases/tag/v1.0.0)

ChainQABench evaluates evidence-grounded question answering over Ethereum data. Its 160 expert-curated questions cover asset flows, exchange attribution, MEV-related interactions, and AMM wash-trading patterns.

| Resource | Contents |
|---|---|
| [Benchmark](benchmark/) | Questions, typed references, grading rules, scorer, prompts, and four task rulebooks |
| [Evidence hierarchy](evidence-hierarchy/) | L1–L4 builders and a worked example tracing a swap pair to its raw logs |
| [Precomputed units and provenance](https://github.com/xhrisxavis23/chainqabench/releases/tag/v1.0.0) | Six analytical unit tables and their membership links in Parquet |

Start with [questions.jsonl](benchmark/questions.jsonl) for model inputs. Keep reference answers separate during evaluation. The paper describes how the authors independently verified the references. The independent verifier, full Ethereum snapshot and external label tables are outside this release.

## Citation

```bibtex
@inproceedings{kim2027chainqabench,
  title = {{ChainQABench}: A Benchmark for Evidence-Grounded Question Answering over Blockchain Data},
  author = {Kim, Seungbin and Jung, Seunghyeon and Kang, Byungsoo and Park, Seongchan and Kim, Gaeun and Jeon, Hyunho and Kim, Daehyun and Lee, Woojin and Jang, Huisu},
  booktitle = {International Conference on Learning Representations},
  year = {2027},
  url = {https://xhrisxavis23.github.io/chainqabench/}
}
```

## Local preview

Run `python3 -m http.server 8000` from this directory and open [localhost](http://localhost:8000/). The site reads all 160 questions, evidence summaries, computation notes, and reference answers from the released JSONL and CSV files. Filter by task, type, or difficulty and share a question with its ID, for example [T3-06](https://xhrisxavis23.github.io/chainqabench/#T3-06). The model comparison uses Table 6, and the four worked examples link to Appendix G.

The Inter and Space Grotesk fonts are distributed under the SIL Open Font License. See the license files in `assets/`.
