"""Check package consistency and score perfect, partial and empty submissions."""
from pathlib import Path
from collections import Counter
import csv
import json
import score

root = Path(__file__).resolve().parent
items = list(csv.DictReader((root / 'ChainQABench_160_item.csv').open(encoding='utf-8')))
questions = [json.loads(s) for s in (root / 'questions.jsonl').read_text().splitlines()]
key, tol, weights = score.load_key(root)
assert len(items) == len(questions) == len(key) == 160
assert set(key) == {q['qid'] for q in questions} == {q['qid'] for q in items}
assert Counter(q['task'] for q in questions) == dict.fromkeys(['T1','T2','T3','T4'],40)
for item, q in zip(items, questions):
    qid = q['qid']
    assert qid == item['qid'] and q['instruction'] == item['question']
    assert set(q['answer_fields']) == set(key[qid]) == set(weights[qid])
    assert sum(weights[qid].values()) == 100
    assert (root / q['system_prompt_path']).is_file()
    assert (root / 'rulebook' / (q['task'] + '_rulebook.md')).is_file()
for submission, expected in [(key, (160,943)), ({'T1-01': key['T1-01']}, (1,3)), ({}, (0,0))]:
    totals = score.summarize(score.score(submission, key, tol, weights))
    assert (totals['items_correct'], totals['fields_correct']) == expected
    print(f"{totals['items_correct']}/160 questions, {totals['fields_correct']}/943 fields")
